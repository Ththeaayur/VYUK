"""
Presence pack (app level) for VYUK, v2.1: Windows auto-start and
single-instance enforcement.

- Auto-start uses the per-user Run key
  (HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run, value
  "Nova" — the pre-rename plumbing name, kept by design so
  existing installs keep their auto-start entry; see the naming
  keep-list in README.md) — no admin rights, no service, no
  installer magic. The
  command launches main.py with --minimized (main.py turns that into
  the NOVA_START_MINIMIZED=1 env var the window reads), through
  pythonw.exe when it sits next to the interpreter so no console
  window flashes at sign-in.
- Single instance uses a QLockFile in the system temp dir. The
  caller must keep the returned object alive for the life of the
  process; dropping it releases the lock.

Mac Phase 6 (Group C): auto-start on macOS is a launchd plist
(~/Library/LaunchAgents/com.vyuk.plist, RunAtLoad, the same
--minimized launch). Why a plist and not SMAppService or an
osascript Login Item: the plist is $0 with no entitlement, no
signing and no new dependency; it is a text file the user can
inspect or delete; it works from source and from the frozen
.app alike; and it is what launchd loads at sign-in whether or
not the app moved. SMAppService needs pyobjc plus the app's
bundle identity, is opaque to debug, and drops the item when
the app moves. The plist is loaded with `launchctl bootstrap
gui/<uid>` (falling back to the legacy `launchctl load`); a
failed load still leaves the entry for the NEXT sign-in, and
the sentence says so. macOS shows LaunchAgents entries in
System Settings → General → Login Items, so the user can see
and remove it there too. Windows behaviour is byte-identical:
every darwin branch is gated on sys.platform == "darwin".

Everything here degrades politely: on a non-Windows machine (or if
winreg / PySide6 are unavailable) the functions return a clear
answer instead of raising — presence niceties must never be the
reason VYUK fails to start.

Standard library only at import time; winreg and PySide6 are
imported lazily inside the functions that need them.
"""

import os
import shlex
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from . import store_base

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALUE_NAME = "Nova"
_LOCK_NAME = "Nova_instance.lock"

# Mac Phase 6 (Group C): the launchd label and plist name.
_DARWIN_LABEL = "com.vyuk"
_DARWIN_PLIST_NAME = "com.vyuk.plist"
_DARWIN_LAUNCH_AGENTS = ("Library", "LaunchAgents")


def _darwin_plist_path(home=None):
    """~/Library/LaunchAgents/com.vyuk.plist (`home` is a test
    seam; None = the real home)."""
    base = Path(home) if home is not None else Path.home()
    return base.joinpath(*_DARWIN_LAUNCH_AGENTS, _DARWIN_PLIST_NAME)


def darwin_autostart_argv():
    """The exact argv launchd runs at sign-in on macOS: the
    frozen .app binary, or the source interpreter + main.py,
    always with --minimized (main.py turns that into
    NOVA_START_MINIMIZED=1 before Qt is imported — the same
    translation Windows uses, so a minimized start hides the
    window to tray / mini orb on Mac too)."""
    from .config import PROJECT_ROOT

    if getattr(sys, "frozen", False):
        return [sys.executable, "--minimized"]
    return [sys.executable, str(PROJECT_ROOT / "main.py"), "--minimized"]


def _darwin_plist_text(argv):
    """The launchd plist for `argv` (RunAtLoad, no KeepAlive —
    VYUK must not relaunch itself after the user quits it)."""
    args = "".join(
        f"\n\t\t<string>{_plist_escape(str(a))}</string>" for a in argv)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        f"\t<key>Label</key>\n\t<string>{_DARWIN_LABEL}</string>\n"
        f"\t<key>ProgramArguments</key>\n\t<array>{args}\n\t</array>\n"
        "\t<key>RunAtLoad</key>\n\t<true/>\n"
        "</dict>\n"
        "</plist>\n")


def _plist_escape(text):
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def _default_launchctl_runner(argv):
    """Run one launchctl argv. Returns an object with a
    ``returncode`` (and ``stderr`` text when available). Never
    raises — a launchctl that cannot run is a failed load, not
    a crash."""
    try:
        done = subprocess.run(
            argv, timeout=10, capture_output=True, text=True,
            check=False)
        return done
    except Exception as exc:  # noqa: BLE001 — launchctl failure is a verdict
        class _Failed:
            returncode = 1
            stderr = f"{type(exc).__name__}: {exc}"

        return _Failed()


def _darwin_launchctl(action, plist_path, label=_DARWIN_LABEL, runner=None):
    """Load or unload the autostart entry with launchctl.
    Returns (ok, detail). Tries the current form first
    (`bootstrap`/`bootout` on gui/<uid>) and falls back to the
    legacy `load`/`unload`; a missing entry on unload is
    success. Never raises."""
    run = runner or _default_launchctl_runner
    try:
        uid = os.getuid()
    except Exception:  # noqa: BLE001 — no uid, use the legacy form only
        uid = None
    attempts = []
    if action == "load":
        if uid is not None:
            attempts.append(["launchctl", "bootstrap", f"gui/{uid}",
                             str(plist_path)])
        attempts.append(["launchctl", "load", str(plist_path)])
    else:
        if uid is not None:
            attempts.append(["launchctl", "bootout", f"gui/{uid}/{label}"])
        attempts.append(["launchctl", "unload", str(plist_path)])
    last_error = ""
    for argv in attempts:
        try:
            done = run(argv)
        except Exception as exc:  # noqa: BLE001 — a runner fault is a failed load
            last_error = f"{type(exc).__name__}: {exc}"
            continue
        if getattr(done, "returncode", 1) == 0:
            return True, ""
        last_error = str(getattr(done, "stderr", "") or "").strip()
        if action == "unload" and "Could not find" in last_error:
            return True, ""
    return False, last_error or "launchctl reported failure"


def autostart_command() -> str:
    """The exact command the Run key should execute at sign-in."""
    if sys.platform == "darwin":
        # The launchd plist carries the argv (see
        # darwin_autostart_argv); this string is the same command
        # for display, not a shell line launchd runs.
        return " ".join(shlex.quote(a) for a in darwin_autostart_argv())
    from .config import PROJECT_ROOT

    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return f'"{exe}" --minimized'
    pythonw = exe.with_name("pythonw.exe")
    interpreter = pythonw if pythonw.exists() else exe
    main_py = PROJECT_ROOT / "main.py"
    return f'"{interpreter}" "{main_py}" --minimized'


def autostart_enabled(home=None) -> bool | None:
    """True/False on Windows; on macOS True when the launchd
    plist exists (the entry launchd loads at sign-in), False
    when it does not. None when not on Windows/macOS (or winreg
    is unavailable) — callers render None as "not available
    here". `home` is a test seam for the darwin path."""
    if sys.platform == "darwin":
        try:
            return _darwin_plist_path(home).is_file()
        except Exception:  # noqa: BLE001 — an unreadable home is unknown
            return None
    if sys.platform != "win32":
        return None
    try:
        import winreg
    except ImportError:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as key:
            try:
                value, _kind = winreg.QueryValueEx(key, _VALUE_NAME)
            except FileNotFoundError:
                return False
            if not isinstance(value, str) or not value.strip():
                return False
            command = value.strip()
            if command.startswith('"'):
                if '"' not in command[1:]:
                    return False
                program = command[1:command.index('"', 1)]
                rest = command[command.index('"', 1) + 1:].strip()
            else:
                parts = command.split(None, 1)
                program = parts[0]
                rest = parts[1].strip() if len(parts) > 1 else ""
            if not program or not Path(program).is_file():
                return False
            name = Path(program).name.casefold()
            if name in ("vyuk.exe", "nova.exe"):
                return True
            if name in ("python.exe", "pythonw.exe"):
                lowered = rest.casefold()
                return "main.py" in lowered
            return False
    except FileNotFoundError:
        return False
    except OSError:
        return None


def set_autostart(enabled: bool, home=None, launchctl_runner=None) -> str:
    """Turn auto-start on/off. Returns a human sentence; never raises."""
    if not isinstance(enabled, bool):
        return ("Auto-start needs a plain yes or no \u2014 "
                "nothing was changed.")
    if sys.platform == "darwin":
        # Mac Phase 6 (Group C): write/remove the launchd plist
        # and load/unload it. The plist is the durable state —
        # launchd reads LaunchAgents at every sign-in — so a
        # launchctl failure now still takes effect at the next
        # sign-in, and the sentence says so.
        plist_path = _darwin_plist_path(home)
        if enabled:
            try:
                store_base.atomic_write(
                    plist_path,
                    _darwin_plist_text(darwin_autostart_argv()))
            except OSError as exc:
                return (f"Could not turn auto-start on: the launchd "
                        f"entry could not be written ({exc})")
            ok, detail = _darwin_launchctl(
                "load", plist_path, runner=launchctl_runner)
            if ok:
                return ("Auto-start is on — VYUK will launch "
                        "(minimized) when you sign in on this Mac.")
            return ("Auto-start is on for the next sign-in — the "
                    "entry is written, but macOS did not load it "
                    "right now"
                    + (f" ({detail})" if detail else "")
                    + ". It will still launch at your next sign-in.")
        ok, detail = _darwin_launchctl(
            "unload", plist_path, runner=launchctl_runner)
        try:
            plist_path.unlink(missing_ok=True)
        except OSError as exc:
            return (f"Could not turn auto-start off: the launchd "
                    f"entry could not be removed ({exc})")
        if ok:
            return ("Auto-start is off — VYUK will no longer launch "
                    "when you sign in on this Mac.")
        return ("Auto-start is off for the next sign-in — the entry "
                "is removed, but macOS did not unload it right now"
                + (f" ({detail})" if detail else "")
                + ". It will not launch at your next sign-in.")
    if sys.platform != "win32":
        return "Auto-start is a Windows feature — this PC isn't running Windows."
    try:
        import winreg
    except ImportError:
        return "Auto-start is unavailable here — the Windows registry module (winreg) is missing."
    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                winreg.SetValueEx(key, _VALUE_NAME, 0, winreg.REG_SZ, autostart_command())
                return "Auto-start is on — VYUK will launch (minimized) when you sign in to Windows."
            try:
                winreg.DeleteValue(key, _VALUE_NAME)
            except FileNotFoundError:
                pass  # already off — deleting a missing value is success
            return "Auto-start is off — VYUK will no longer launch when you sign in."
    except OSError as e:
        return f"Could not change auto-start: {e}"


class _FailOpenLock:
    """Truth stand-in returned when QLockFile can't even be imported.

    Presence is a nicety: if PySide6 is somehow absent, launching a
    (theoretically duplicate) VYUK beats refusing to launch at all.
    """


def _lock_holder_verdict(pid):
    if sys.platform == "win32":
        return _lock_holder_verdict_windows(pid)
    if sys.platform.startswith("linux"):
        return _lock_holder_verdict_linux(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return "dead"
    except PermissionError:
        return "unknown"
    except OSError:
        return "unknown"
    return "unknown"


def _lock_holder_verdict_linux(pid):
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except FileNotFoundError:
        return "dead"
    except OSError:
        return "unknown"
    argv = [part.decode("utf-8", "replace")
            for part in raw.split(b"\0") if part]
    if not argv:
        return "unknown"
    exe = Path(argv[0]).name.lower()
    if exe.startswith("vyuk"):
        return "vyuk"
    if exe.startswith("python"):
        if any(Path(arg).name == "main.py" for arg in argv[1:]):
            return "vyuk"
        return "other"
    return "other"


def _lock_holder_verdict_windows(pid):
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            if ctypes.get_last_error() == 87:
                return "dead"
            return "unknown"
        try:
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            ok = kernel32.QueryFullProcessImageNameW(
                handle, 0, buffer, ctypes.byref(size))
            if not ok:
                return "unknown"
            exe = Path(buffer.value).name.lower()
        finally:
            kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        return "unknown"
    if exe == "vyuk.exe":
        return "vyuk"
    if exe in ("python.exe", "pythonw.exe"):
        return "unknown"
    return "other"


def _recover_stale_lock(lock, lock_path):
    try:
        pid, _appname, hostname = lock.getLockInfo()
    except Exception:  # noqa: BLE001
        return False
    if not pid or pid == os.getpid():
        try:
            return bool(lock.removeStaleLockFile())
        except Exception:  # noqa: BLE001
            return False
    try:
        local_host = socket.gethostname()
    except Exception:  # noqa: BLE001
        return False
    if hostname and hostname.lower() != local_host.lower():
        return False
    if _lock_holder_verdict(int(pid)) not in ("dead", "other"):
        return False
    try:
        before = lock_path.stat()
        content = lock_path.read_bytes()
        after = lock_path.stat()
    except OSError:
        return False
    if (before.st_ino, before.st_mtime_ns, before.st_size) != (
            after.st_ino, after.st_mtime_ns, after.st_size):
        return False
    if _lock_holder_verdict(int(pid)) not in ("dead", "other"):
        return False
    try:
        current = lock_path.stat()
        if (current.st_ino, current.st_mtime_ns,
                current.st_size) != (
                after.st_ino, after.st_mtime_ns, after.st_size):
            return False
        if lock_path.read_bytes() != content:
            return False
        lock_path.unlink()
    except OSError:
        return False
    return True


def acquire_single_instance(lock_path=None):
    """Try to claim VYUK's single-instance lock.

    Returns the live lock object on success (KEEP IT REFERENCED —
    garbage-collecting it releases the lock), None when another
    instance already holds it. If PySide6 is unavailable, returns a
    truthy dummy (fail-open). The lock is marked never-stale
    (setStaleLockTime(0)) so a long-running VYUK can never have
    its lock stolen by age; instead, a failed claim is recovered
    only when the recorded holder is provably not a live VYUK on
    this machine (dead pid, or a pid reused by an unrelated
    process). A live VYUK, an unverifiable holder, or a lock
    recorded on another host is never touched.
    """
    try:
        from PySide6.QtCore import QLockFile
    except Exception:  # noqa: BLE001 — fail-open by design, see docstring
        return _FailOpenLock()
    path = Path(lock_path) if lock_path is not None else (
        Path(tempfile.gettempdir()) / _LOCK_NAME)
    lock = QLockFile(str(path))
    lock.setStaleLockTime(0)
    if lock.tryLock(3000):
        return lock
    if _recover_stale_lock(lock, path) and lock.tryLock(3000):
        return lock
    return None
