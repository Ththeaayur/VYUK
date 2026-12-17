"""Shared macOS seam for the skills_system* / skills_plus* families.

Mac Phase 6, Group D. One place owns every macOS command the system
tools need (launchctl, pmset, system_profiler, diskutil, ioreg,
osascript, networksetup, scutil, lpstat, softwareupdate, airport,
log, dscl, socketfilterfw, spctl, fdesetup, csrutil, systemsetup,
defaults, say) so the fifteen impl modules do not each re-derive
them — and so tests can fake the whole macOS surface by patching
one seam: :func:`_mac_run`.

Design rules (the house rules, applied to Mac):

* ``_is_macos()`` is the dispatch check: ``sys.platform == "darwin"``
  on a real Mac, or ``VYUK_PLATFORM`` normalising to darwin — the
  same override the platform backend honours (``core/platform``),
  so Linux tests can drive the darwin branches with
  ``VYUK_PLATFORM=darwin``. It changes which branch is SELECTED,
  never what the host OS actually is.
* ``_mac_run`` never raises and never uses a shell: (returncode,
  stdout, stderr); -1 when the command could not be started.
  stdin is /dev/null so a prompting tool fails visibly instead of
  hanging. No cancel_token here — every Mac command in this seam
  is a fast read; the one slow one (``softwareupdate --list``)
  carries its own timeout.
* Parsers are pure functions of command text (canned-output
  testable), exactly like the Windows ``_parse_*`` helpers. A
  parser returns ``None``/``[]`` when its input cannot be read —
  callers report that, never an invented fact.
* Nothing here claims a success the OS did not confirm: setters
  read their state back through the same seam.
* No new dependencies: everything is a stock macOS command or
  stdlib (``plistlib`` for LaunchAgents, ``json`` for
  ``system_profiler -json``).

What is deliberately NOT in this seam: volume (Group A),
hotkeys (Group B), TCC/autostart of VYUK itself (Group C),
Tesseract (Group E). ``list_startup_programs`` /
``set_startup_program`` manage OTHER apps' sign-in entries —
that is a skills tool, not VYUK's own autostart
(``core/presence.py``), which stays with Group C.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path


def _is_macos() -> bool:
    """True on macOS, or when the VYUK_PLATFORM override asks for
    darwin (tests / porting work — same convention as
    ``core.platform._requested_platform``)."""
    if sys.platform == "darwin":
        return True
    override = (os.environ.get("VYUK_PLATFORM") or "").strip().lower()
    return override == "darwin" or override.startswith("mac")


def _mac_refusal(feature: str, reason: str) -> str:
    """The standard honest refusal for a tool with no macOS
    equivalent: names the Windows feature and says why macOS
    has no answer for it. Never a fake success, never a crash."""
    return (f"{feature} is not available on macOS — {reason}")


def _mac_run(args: list[str], timeout: int = 30) -> tuple[int, str, str]:
    """Run one macOS command, capturing output. Returns
    (returncode, stdout, stderr); -1 when the command could not
    be started at all, -2 on timeout, with the reason in stderr.
    Never raises, never uses a shell, stdin is /dev/null."""
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "stdin": subprocess.DEVNULL,
    }
    try:
        completed = subprocess.run(args, **kwargs)
        return completed.returncode, completed.stdout or "", completed.stderr or ""
    except FileNotFoundError:
        return -1, "", f"{args[0]} was not found on this Mac."
    except subprocess.TimeoutExpired:
        return -2, "", f"{args[0]} took longer than {timeout} seconds and was stopped."
    except Exception as e:  # noqa: BLE001
        return -1, "", str(e)


# ---------------------------------------------------------------------------
# launchctl — services (list_services / service_control) and scheduled
# jobs (task_scheduler_control); user domain only, never system daemons
# ---------------------------------------------------------------------------


def _parse_launchctl_list(text: str) -> list[dict]:
    """Parse ``launchctl list`` rows: PID, status, label.

    Lines look like ``123\t0\tcom.apple.Finder`` (running) or
    ``-\t0\tcom.example.job`` (loaded, not running) or
    ``-\t78\tcom.example.failed`` (last exit 78). The header line
    (``PID  Status  Label``) is skipped. Pure function."""
    jobs: list[dict] = []
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        if parts[0] == "PID" and parts[1] == "Status":
            continue
        pid, status, label = parts[0], parts[1], parts[2]
        if not label or label == "-":
            continue
        try:
            exit_status = int(status)
        except ValueError:
            exit_status = 0
        jobs.append({
            "label": label,
            "pid": None if pid == "-" else pid,
            "running": pid != "-",
            "status": exit_status,
        })
    return jobs


def _parse_launchctl_list_one(text: str) -> dict | None:
    """Parse ``launchctl list <label>`` (a plist-style dict dump)
    into {pid, last_exit_status}, or None when the job is not
    listed. ``"PID" = 123;`` present means running; absent (or
    ``"PID" = 0;``) means loaded but not running."""
    if not (text or "").strip():
        return None
    pid_match = re.search(r'"PID"\s*=\s*(\d+)\s*;', text)
    status_match = re.search(r'"LastExitStatus"\s*=\s*(-?\d+)\s*;', text)
    if pid_match is None and status_match is None:
        return None
    pid = int(pid_match.group(1)) if pid_match else 0
    return {
        "pid": pid,
        "running": pid > 0,
        "status": int(status_match.group(1)) if status_match else 0,
    }


def launchctl_list() -> list[dict] | None:
    """The user-domain launchd jobs [{label, pid, running,
    status}], or None when launchctl itself cannot be read."""
    rc, out, _err = _mac_run(["launchctl", "list"], timeout=30)
    if rc != 0:
        return None
    return _parse_launchctl_list(out)


def launchctl_job_state(label: str) -> dict | None:
    """One job's state from ``launchctl list <label>``, or None
    when no such user-domain job exists."""
    rc, out, _err = _mac_run(["launchctl", "list", label], timeout=30)
    if rc != 0:
        return None
    return _parse_launchctl_list_one(out)


def _launchctl_uid_domain() -> str:
    """``gui/<uid>`` — the per-user launchd domain for
    enable/disable/kickstart/bootout."""
    return f"gui/{os.getuid()}"


def launchctl_start(label: str) -> bool:
    rc, _out, _err = _mac_run(["launchctl", "start", label], timeout=30)
    return rc == 0


def launchctl_stop(label: str) -> bool:
    rc, _out, _err = _mac_run(["launchctl", "stop", label], timeout=30)
    return rc == 0


def launchctl_kickstart(label: str) -> bool:
    rc, _out, _err = _mac_run(
        ["launchctl", "kickstart", "-k", f"{_launchctl_uid_domain()}/{label}"],
        timeout=30)
    return rc == 0


def launchctl_enable(label: str) -> bool:
    rc, _out, _err = _mac_run(
        ["launchctl", "enable", f"{_launchctl_uid_domain()}/{label}"],
        timeout=30)
    return rc == 0


def launchctl_disable(label: str) -> bool:
    rc, _out, _err = _mac_run(
        ["launchctl", "disable", f"{_launchctl_uid_domain()}/{label}"],
        timeout=30)
    return rc == 0


def launchctl_bootout(label: str) -> bool:
    rc, _out, _err = _mac_run(
        ["launchctl", "bootout", f"{_launchctl_uid_domain()}/{label}"],
        timeout=30)
    return rc == 0


def launchctl_bootstrap(plist: str) -> bool:
    rc, _out, _err = _mac_run(
        ["launchctl", "bootstrap", _launchctl_uid_domain(), plist],
        timeout=30)
    return rc == 0


# ---------------------------------------------------------------------------
# launchctl environment — env_var on macOS (launchd user environment)
# ---------------------------------------------------------------------------


def _parse_launchctl_export(text: str) -> dict[str, str]:
    """Parse ``launchctl export`` lines: ``NAME=value; export NAME;``
    (values may be double-quoted). Pure function."""
    env: dict[str, str] = {}
    for line in (text or "").splitlines():
        match = re.match(
            r"^([A-Za-z_][A-Za-z0-9_]*)=(.*);\s*export\s+\1\s*;\s*$",
            line.strip())
        if not match:
            continue
        value = match.group(2).strip()
        if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
            value = value[1:-1]
        env[match.group(1)] = value
    return env


def launchctl_env_list() -> dict[str, str] | None:
    """The launchd user environment {name: value}, or None when
    it cannot be read."""
    rc, out, _err = _mac_run(["launchctl", "export"], timeout=30)
    if rc != 0:
        return None
    return _parse_launchctl_export(out)


def launchctl_getenv(name: str) -> str | None:
    """One launchd environment value, or None when unset /
    unreadable. ``launchctl getenv`` prints the value (possibly
    empty) and exits 0 either way, so an empty answer means
    'not set' here."""
    rc, out, _err = _mac_run(["launchctl", "getenv", name], timeout=15)
    if rc != 0:
        return None
    value = (out or "").strip()
    return value if value else None


def launchctl_setenv(name: str, value: str) -> bool:
    """Set a launchd environment value. Session-only: it applies
    to GUI apps launched from now on, and does NOT survive a
    logout — the caller must say so."""
    rc, _out, _err = _mac_run(
        ["launchctl", "setenv", name, value], timeout=15)
    return rc == 0


# ---------------------------------------------------------------------------
# system_profiler — hardware / GPU / USB+Bluetooth / displays
# ---------------------------------------------------------------------------


def system_profiler_json(*data_types: str) -> dict | None:
    """``system_profiler <types> -json`` parsed, or None when it
    cannot be read. Slow (~1 s) — callers use it once per tool
    call, never in a loop."""
    rc, out, _err = _mac_run(
        ["system_profiler", *data_types, "-json"], timeout=60)
    if rc != 0 or not (out or "").strip():
        return None
    try:
        parsed = json.loads(out)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _parse_sp_displays(data: dict | None) -> list[dict]:
    """[{name, resolution, main}] from SPDisplaysDataType JSON.
    Resolution is the UI (points) resolution, not the backing
    pixel count — Retina displays report e.g. '2560 x 1440',
    and the caller says so."""
    entries = (data or {}).get("SPDisplaysDataType") or []
    displays: list[dict] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("_name") or "Display"
        raw_res = str(entry.get("spdisplays_resolution") or "")
        resolution = raw_res.split("@")[0].strip()
        main = str(entry.get("spdisplays_main", "")).lower() in ("yes", "true")
        displays.append({"name": name, "resolution": resolution,
                         "main": main})
    if displays and not any(d["main"] for d in displays):
        displays[0]["main"] = True
    return displays


def _parse_sp_gpus(data: dict | None) -> list[str]:
    """['Model — VRAM', ...] from SPDisplaysDataType JSON. Apple
    Silicon reports unified memory (no separate VRAM figure) —
    that is stated, not invented."""
    entries = (data or {}).get("SPDisplaysDataType") or []
    found: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        model = entry.get("sppci_model") or entry.get("_name") or ""
        if not model:
            continue
        vram = entry.get("spdisplays_vram")
        if vram:
            found.append(f"{model} — {vram} VRAM")
        else:
            found.append(f"{model} (unified memory — no separate VRAM figure)")
    return found


def _parse_sp_usb_bluetooth(data: dict | None) -> list[dict] | None:
    """[{name, kind}] for present USB + Bluetooth devices from
    SPUSBDataType / SPBluetoothDataType JSON, or None when
    neither type answered."""
    if data is None:
        return None
    devices: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for entry in data.get("SPUSBDataType") or []:
        if not isinstance(entry, dict):
            continue
        for item in entry.get("_items") or []:
            if not isinstance(item, dict):
                continue
            name = (item.get("_name") or "").strip()
            if not name:
                continue
            key = (name, "USB")
            if key not in seen:
                seen.add(key)
                devices.append({"name": name, "kind": "USB"})
    for entry in data.get("SPBluetoothDataType") or []:
        if not isinstance(entry, dict):
            continue
        for section in ("spbluetooth_device_connected",
                        "spbluetooth_device_notconnected"):
            for item in entry.get(section) or []:
                if not isinstance(item, dict):
                    continue
                name = (item.get("_name") or "").strip()
                if not name:
                    continue
                key = (name, "Bluetooth")
                if key not in seen:
                    seen.add(key)
                    devices.append({"name": name, "kind": "Bluetooth"})
    return devices


# ---------------------------------------------------------------------------
# ioreg — battery (AppleSmartBattery) and idle time (IOHIDSystem)
# ---------------------------------------------------------------------------


def _parse_ioreg_battery(text: str) -> dict | None:
    """{design_mah, max_mah, cycles} from ``ioreg -rn
    AppleSmartBattery`` text, or None when no battery answers
    (a desktop Mac has none — that is a fact, not an error)."""
    design = re.search(r'"DesignCapacity"\s*=\s*(\d+)', text or "")
    maximum = re.search(r'"MaxCapacity"\s*=\s*(\d+)', text or "")
    cycles = re.search(r'"CycleCount"\s*=\s*(\d+)', text or "")
    if design is None or maximum is None:
        return None
    return {
        "design_mah": int(design.group(1)),
        "max_mah": int(maximum.group(1)),
        "cycles": int(cycles.group(1)) if cycles else None,
    }


def ioreg_battery() -> dict | None:
    rc, out, _err = _mac_run(
        ["ioreg", "-rn", "AppleSmartBattery"], timeout=15)
    if rc != 0:
        return None
    return _parse_ioreg_battery(out)


def _parse_hid_idle(text: str) -> float | None:
    """Seconds since the last input, from ``ioreg -c IOHIDSystem``
    (``"HIDIdleTime"`` is nanoseconds). None when unreadable."""
    match = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', text or "")
    if match is None:
        return None
    return int(match.group(1)) / 1_000_000_000.0


def hid_idle_seconds() -> float | None:
    rc, out, _err = _mac_run(["ioreg", "-c", "IOHIDSystem"], timeout=15)
    if rc != 0:
        return None
    return _parse_hid_idle(out)


# ---------------------------------------------------------------------------
# pmset — power settings, assertions, hibernate, display sleep
# ---------------------------------------------------------------------------


def _parse_pmset_g(text: str) -> dict[str, str]:
    """{setting: value} from ``pmset -g`` text (lines like
    `` displaysleep 10`` / `` hibernatemode 3``). Pure."""
    settings: dict[str, str] = {}
    for line in (text or "").splitlines():
        match = re.match(r"^\s+(\S+)\s+(\S+)\s*$", line)
        if match:
            settings[match.group(1)] = match.group(2)
    return settings


def pmset_get() -> dict | None:
    """Current pmset settings, or None when pmset cannot be read."""
    rc, out, _err = _mac_run(["pmset", "-g"], timeout=15)
    if rc != 0:
        return None
    return _parse_pmset_g(out)


def _parse_pmset_assertions(text: str) -> list[str]:
    """The non-zero assertions from ``pmset -g assertions``:
    lines like ``PreventUserIdleSystemSleep  1`` plus the owning
    processes under 'Listed by owning process'. Pure."""
    entries: list[str] = []
    in_listed = False
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("Listed by owning process"):
            in_listed = True
            continue
        if in_listed:
            if stripped.startswith("pid "):
                entries.append(stripped)
            continue
        match = re.match(r"^([A-Za-z]+)\s+(\d+)\s*$", stripped)
        if match and int(match.group(2)) != 0:
            entries.append(f"{match.group(1)} ({match.group(2)})")
    return entries


def pmset_assertions() -> list[str] | None:
    """Non-zero sleep assertions, or None when pmset cannot be
    read. [] means nothing is keeping the Mac awake."""
    rc, out, _err = _mac_run(["pmset", "-g", "assertions"], timeout=15)
    if rc != 0:
        return None
    return _parse_pmset_assertions(out)


def pmset_set(scope: str, setting: str, value: str) -> tuple[bool, str]:
    """``pmset -<scope> <setting> <value>`` (scope 'a'/'b'/'c').
    Returns (ok, stderr-tail). Changing pmset settings needs
    administrator privileges — a non-admin VYUK gets a clear
    failure here, never a fake success."""
    rc, _out, err = _mac_run(
        ["pmset", f"-{scope}", setting, value], timeout=15)
    if rc == 0:
        return True, ""
    detail = (err or "").strip().splitlines()
    return False, detail[-1][:200] if detail else "pmset failed."


def _parse_pmset_custom(text: str) -> dict[str, dict[str, str]]:
    """{profile: {setting: value}} from ``pmset -g custom`` text.
    Sections are headed 'AC Power:', 'Battery Power:', 'UPS Power:'
    — keys normalised to 'ac' / 'battery' / 'ups'. Pure function."""
    profiles: dict[str, dict[str, str]] = {}
    current: str | None = None
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.endswith("Power:"):
            key = stripped[:-len(" Power:")].strip().lower()
            current = {"ac": "ac", "battery": "battery",
                       "ups": "ups"}.get(key)
            if current is not None:
                profiles.setdefault(current, {})
            continue
        if current is None:
            continue
        match = re.match(r"^(\S+)\s+(\S+)\s*$", stripped)
        if match:
            profiles[current][match.group(1)] = match.group(2)
    return profiles


def pmset_custom() -> dict[str, dict[str, str]] | None:
    """Per-power-source pmset settings, or None when pmset cannot
    be read. The read-back for per-scope changes."""
    rc, out, _err = _mac_run(["pmset", "-g", "custom"], timeout=15)
    if rc != 0:
        return None
    return _parse_pmset_custom(out)


# ---------------------------------------------------------------------------
# diskutil — physical disks, SMART, eject
# ---------------------------------------------------------------------------


def _parse_diskutil_list(text: str) -> list[dict]:
    """[{device, name, size, whole}] for whole disks from
    ``diskutil list`` text. Volume rows (indented, ``disk0s1``)
    are skipped — only whole disks (``/dev/disk0`` headers)."""
    disks: list[dict] = []
    current: dict | None = None
    for line in (text or "").splitlines():
        header = re.match(r"^/dev/(disk\d+)\s+\(([^)]+)\):\s*$", line)
        if header:
            if current is not None:
                disks.append(current)
            current = {"device": header.group(1),
                       "name": header.group(2).strip(),
                       "size": "", "whole": True}
            continue
        if current is None:
            continue
        size_match = re.match(
            r"^\s+#:\s+TYPE NAME\s+SIZE\s+IDENTIFIER\s*$", line)
        if size_match:
            continue
        row = re.match(
            r"^\s+\d+:\s+\S+\s+.*?\s+(\*?[\d.]+ [KMGT]B)\s+(disk\d+s?\d*)\s*$",
            line)
        if row and row.group(2) == current["device"]:
            current["size"] = row.group(1).lstrip("*")
    if current is not None:
        disks.append(current)
    return disks


def _parse_diskutil_info(text: str) -> dict:
    """{media_name, solid_state, smart, volume_name, mount_point,
    removable} from ``diskutil info`` text. Missing keys are ''
    / None — never guessed."""
    fields: dict[str, str] = {}
    for line in (text or "").splitlines():
        key, sep, value = line.partition(":")
        if sep:
            fields[key.strip()] = value.strip()
    smart = fields.get("SMART Status", "")
    return {
        "media_name": fields.get("Device / Media Name", ""),
        "solid_state": fields.get("Solid State", ""),
        "smart": smart,
        "volume_name": fields.get("Volume Name", ""),
        "mount_point": fields.get("Mount Point", ""),
        "removable": fields.get("Removable Media", ""),
        "device": fields.get("Device Node", ""),
    }


def diskutil_list() -> list[dict] | None:
    rc, out, _err = _mac_run(["diskutil", "list"], timeout=30)
    if rc != 0:
        return None
    return _parse_diskutil_list(out)


def diskutil_info(device: str) -> dict | None:
    rc, out, _err = _mac_run(["diskutil", "info", device], timeout=15)
    if rc != 0:
        return None
    return _parse_diskutil_info(out)


def diskutil_eject(target: str) -> tuple[bool, str]:
    """``diskutil eject <target>`` (volume name, mount point or
    device node). Returns (ok, detail)."""
    rc, out, err = _mac_run(["diskutil", "eject", target], timeout=30)
    if rc == 0:
        return True, (out or "").strip()
    detail = ((err or out) or "").strip().splitlines()
    return False, detail[-1][:200] if detail else "diskutil eject failed."


def diskutil_list_external() -> list[dict] | None:
    """Whole disks whose media is external, from ``diskutil list
    external``. Same row shape as :func:`diskutil_list`."""
    rc, out, _err = _mac_run(["diskutil", "list", "external"], timeout=30)
    if rc != 0:
        return None
    return _parse_diskutil_list(out)


# ---------------------------------------------------------------------------
# softwareupdate — pending macOS updates (windows_update_status,
# update_restart_planner)
# ---------------------------------------------------------------------------


def _parse_softwareupdate_list(text: str) -> tuple[list[str], bool]:
    """([update titles], needs_restart) from ``softwareupdate
    --list`` text. A title line starts with ``* Label: ``; the
    restart marker rides on the following Title line (``...,
    Action: restart,``) — not on a line of its own, so the
    check looks for ``Action: restart`` anywhere in the line.
    Pure function."""
    titles: list[str] = []
    needs_restart = False
    current_has_title = False
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("* Label:"):
            title = stripped[len("* Label:"):].strip()
            if title:
                titles.append(title)
                current_has_title = True
            continue
        if current_has_title and "action: restart" in stripped.lower():
            needs_restart = True
    return titles, needs_restart


def softwareupdate_pending() -> tuple[int, list[str], bool] | None:
    """(count, titles, needs_restart) of pending macOS updates,
    or None when softwareupdate cannot be read. ``softwareupdate
    --list`` can take a while on first run — 120 s timeout."""
    rc, out, _err = _mac_run(["softwareupdate", "--list"], timeout=120)
    if rc != 0:
        return None
    titles, needs_restart = _parse_softwareupdate_list(out)
    return len(titles), titles, needs_restart


# ---------------------------------------------------------------------------
# CUPS printing — lpstat / lpoptions / lp / lpq
# ---------------------------------------------------------------------------


def _parse_lpstat(text: str) -> tuple[list[str], str | None]:
    """([printer names], default printer or None) from
    ``lpstat -p -d`` text: ``printer NAME ...`` lines and the
    ``system default destination: NAME`` line. Pure."""
    printers: list[str] = []
    default: str | None = None
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("printer "):
            name = stripped[len("printer "):].split()[0]
            printers.append(name)
        elif stripped.startswith("system default destination:"):
            default = stripped.split(":", 1)[1].strip() or None
    return printers, default


def lpstat_printers() -> tuple[list[str], str | None] | None:
    """(printers, default) from CUPS, or None when lpstat cannot
    be read."""
    rc, out, _err = _mac_run(["lpstat", "-p", "-d"], timeout=30)
    if rc != 0:
        return None
    return _parse_lpstat(out)


def lpoptions_default(name: str) -> bool:
    rc, _out, _err = _mac_run(["lpoptions", "-d", name], timeout=30)
    return rc == 0


def lp_print(path: str) -> tuple[bool, str]:
    """``lp <path>`` — returns (ok, job-id-or-detail). The job id
    (``request id is <printer>-<n>``) is the handle the caller
    verifies with lpq."""
    rc, out, err = _mac_run(["lp", "--", path], timeout=60)
    if rc != 0:
        detail = ((err or out) or "").strip().splitlines()
        return False, detail[-1][:200] if detail else "lp failed."
    match = re.search(r"request id is (\S+)", out or "")
    return True, match.group(1) if match else ""


def lpq_has_file(filename: str) -> bool:
    """True when ``lpq`` shows a queued job for this file name —
    the read-back that proves a print job actually queued."""
    rc, out, _err = _mac_run(["lpq"], timeout=30)
    if rc != 0:
        return False
    from .tool_outcome import print_job_matches

    for line in (out or "").splitlines():
        if print_job_matches(line, filename):
            return True
        fields = line.split()
        if any(print_job_matches(field, filename)
               for field in fields):
            return True
    return False


# ---------------------------------------------------------------------------
# Wi-Fi signal — airport -I
# ---------------------------------------------------------------------------


def _parse_airport_rssi(text: str) -> int | None:
    """The dBm RSSI from ``airport -I`` text (``agrCtlRSSI:
    -55``), or None when not connected / unreadable."""
    match = re.search(r"agrCtlRSSI:\s*(-?\d+)", text or "")
    if match is None:
        return None
    return int(match.group(1))


def _rssi_to_pct(rssi: int) -> int:
    """dBm → 0–100%, the same shape as netsh's signal %:
    -50 dBm or better is 100%, -100 dBm or worse is 0%."""
    return max(0, min(100, 2 * (rssi + 100)))


def airport_signal_pct() -> int | None:
    """Current Wi-Fi signal as a percentage, or None when it
    cannot be read (Wi-Fi off, not connected)."""
    rc, out, _err = _mac_run(
        ["/System/Library/PrivateFrameworks/Apple80211.framework"
         "/Versions/Current/Resources/airport", "-I"],
        timeout=15)
    if rc != 0:
        return None
    rssi = _parse_airport_rssi(out)
    if rssi is None:
        return None
    return _rssi_to_pct(rssi)


# ---------------------------------------------------------------------------
# osascript — volume settings (mic), login items (startup)
# ---------------------------------------------------------------------------


def _parse_volume_settings(text: str) -> dict | None:
    """{input_volume, output_volume, output_muted} from
    ``osascript -e 'get volume settings'`` text, e.g.
    ``{output volume:50, input volume:70, alert volume:100,
    output muted:false}``. None when unparseable."""
    match = re.search(r"input volume:\s*(\d+)", text or "")
    out_match = re.search(r"output volume:\s*(\d+)", text or "")
    mute_match = re.search(r"output muted:\s*(true|false)", text or "")
    if match is None or out_match is None:
        return None
    return {
        "input_volume": int(match.group(1)),
        "output_volume": int(out_match.group(1)),
        "output_muted": (mute_match.group(1) == "true"
                         if mute_match else False),
    }


def osascript_volume_settings() -> dict | None:
    rc, out, _err = _mac_run(
        ["osascript", "-e", "get volume settings"], timeout=15)
    if rc != 0:
        return None
    return _parse_volume_settings(out)


def osascript_set_input_volume(level: int) -> bool:
    rc, _out, _err = _mac_run(
        ["osascript", "-e", f"set volume input volume {int(level)}"],
        timeout=15)
    return rc == 0


def _parse_login_items(text: str) -> list[str]:
    """[login-item names] from ``osascript`` output. osascript
    prints a comma-separated list; a name containing a comma
    would split wrongly — that edge is documented, not hidden:
    names with commas are rare for login items, and the list
    still shows them (split) rather than dropping the entry."""
    raw = (text or "").strip()
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def osascript_login_items() -> list[str] | None:
    """Names of the user's Login Items, or None when System
    Events cannot be read (e.g. Automation permission denied)."""
    rc, out, err = _mac_run(
        ["osascript", "-e",
         'tell application "System Events" to get the name of every login item'],
        timeout=30)
    if rc != 0:
        return None
    _ = err
    return _parse_login_items(out)


def osascript_login_item_path(name: str) -> str | None:
    """The path of one Login Item, or None when it has none /
    cannot be read. Used to restore a disabled item exactly."""
    rc, out, _err = _mac_run(
        ["osascript", "-e",
         f'tell application "System Events" to get the path of login item "{name}"'],
        timeout=15)
    if rc != 0:
        return None
    path = (out or "").strip()
    return path if path else None


def osascript_delete_login_item(name: str) -> bool:
    rc, _out, _err = _mac_run(
        ["osascript", "-e",
         f'tell application "System Events" to delete login item "{name}"'],
        timeout=15)
    return rc == 0


def osascript_add_login_item(name: str, path: str, hidden: bool = False) -> bool:
    hidden_word = "true" if hidden else "false"
    rc, _out, _err = _mac_run(
        ["osascript", "-e",
         f'tell application "System Events" to make login item at end '
         f'with properties {{name:"{name}", path:"{path}", hidden:{hidden_word}}}'],
        timeout=15)
    return rc == 0


# ---------------------------------------------------------------------------
# LaunchAgents — the plist side of startup programs
# ---------------------------------------------------------------------------


def _read_launchagent_plist(path: Path) -> dict | None:
    """{label, program, disabled, run_at_load} from one
    LaunchAgent plist, or None when it cannot be read. stdlib
    plistlib — no new dependency."""
    try:
        import plistlib

        with path.open("rb") as fh:
            data = plistlib.load(fh)
    except Exception:  # noqa: BLE001 — a bad plist is skipped, never fatal
        return None
    if not isinstance(data, dict):
        return None
    label = str(data.get("Label") or path.stem)
    program = ""
    args = data.get("ProgramArguments")
    if isinstance(args, list) and args:
        program = str(args[0])
    elif isinstance(data.get("Program"), str):
        program = str(data["Program"])
    return {
        "label": label,
        "program": program,
        "disabled": bool(data.get("Disabled", False)),
        "run_at_load": bool(data.get("RunAtLoad", False)),
        "path": str(path),
    }


def launchagent_plists() -> list[dict]:
    """The user's + system LaunchAgents [{label, program,
    disabled, run_at_load, path}]. /Library entries are
    all-users (admin territory for changes — listed, never
    silently changed)."""
    found: list[dict] = []
    seen: set[str] = set()
    for base in (Path.home() / "Library" / "LaunchAgents",
                 Path("/Library/LaunchAgents")):
        if not base.is_dir():
            continue
        for plist_path in sorted(base.glob("*.plist")):
            entry = _read_launchagent_plist(plist_path)
            if entry is None:
                continue
            entry["all_users"] = str(base).startswith("/Library/")
            key = entry["label"]
            if key in seen:
                continue
            seen.add(key)
            found.append(entry)
    return found


# ---------------------------------------------------------------------------
# Users — dscl
# ---------------------------------------------------------------------------


def _parse_dscl_users(text: str) -> list[dict]:
    """[{name, uid}] from ``dscl . list /Users UniqueID`` text.
    System accounts (uid < 500, names starting with '_') are
    dropped — they are not people. Pure function."""
    users: list[dict] = []
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        name, uid_raw = parts[0], parts[1]
        try:
            uid = int(uid_raw)
        except ValueError:
            continue
        if uid < 500 or name.startswith("_"):
            continue
        users.append({"name": name, "uid": uid})
    return users


def dscl_users() -> list[dict] | None:
    rc, out, _err = _mac_run(
        ["dscl", ".", "list", "/Users", "UniqueID"], timeout=15)
    if rc != 0:
        return None
    return _parse_dscl_users(out)


# ---------------------------------------------------------------------------
# VPN — scutil --nc
# ---------------------------------------------------------------------------


def _parse_scutil_nc_list(text: str) -> list[dict]:
    """[{name, status}] from ``scutil --nc list`` text. Lines
    look like ``***VPN (IKEv2) Service Name ...`` — the parse is
    positional: a service line starts with ``***`` and carries
    ``(Connected)`` / ``(Disconnected)`` / ``(Connecting)``.
    Pure function."""
    services: list[dict] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped.startswith("***"):
            continue
        match = re.search(r"\((Connected|Disconnected|Connecting|Disconnecting)\)",
                          stripped)
        status = match.group(1) if match else "Unknown"
        name = re.sub(r"^\*+\s*", "", stripped)
        name = re.sub(r"\s*\((Connected|Disconnected|Connecting|Disconnecting)\)\s*$",
                      "", name).strip()
        # Drop the leading service-type parenthetical, e.g.
        # "(IKEv2) Office VPN" -> "Office VPN" is NOT done: the
        # type is part of how the user recognises it in System
        # Settings, so it stays.
        if name:
            services.append({"name": name, "status": status})
    return services


def scutil_nc_list() -> list[dict] | None:
    rc, out, _err = _mac_run(["scutil", "--nc", "list"], timeout=15)
    if rc != 0:
        return None
    return _parse_scutil_nc_list(out)


def scutil_nc_start(name: str) -> tuple[bool, str]:
    rc, _out, err = _mac_run(["scutil", "--nc", "start", name], timeout=90)
    if rc == 0:
        return True, ""
    detail = (err or "").strip().splitlines()
    return False, detail[-1][:200] if detail else "scutil failed."


def scutil_nc_stop(name: str) -> tuple[bool, str]:
    rc, _out, err = _mac_run(["scutil", "--nc", "stop", name], timeout=30)
    if rc == 0:
        return True, ""
    detail = (err or "").strip().splitlines()
    return False, detail[-1][:200] if detail else "scutil failed."


# ---------------------------------------------------------------------------
# Time sync — systemsetup
# ---------------------------------------------------------------------------


def _parse_systemsetup_time(text: str) -> dict:
    """{using_network_time, server} from ``systemsetup
    -getusingnetworktime`` + ``-getnetworktimeserver`` text."""
    result: dict = {"using_network_time": None, "server": None}
    for line in (text or "").splitlines():
        if line.startswith("Network Time:"):
            result["using_network_time"] = line.split(":", 1)[1].strip()
        elif line.startswith("Network Time Server:"):
            result["server"] = line.split(":", 1)[1].strip()
    return result


def systemsetup_time_status() -> dict | None:
    rc1, out1, _e1 = _mac_run(
        ["systemsetup", "-getusingnetworktime"], timeout=15)
    rc2, out2, _e2 = _mac_run(
        ["systemsetup", "-getnetworktimeserver"], timeout=15)
    if rc1 != 0 and rc2 != 0:
        return None
    merged = _parse_systemsetup_time((out1 or "") + "\n" + (out2 or ""))
    return merged


# ---------------------------------------------------------------------------
# Security posture — spctl (Gatekeeper), fdesetup (FileVault),
# socketfilterfw (firewall), csrutil (SIP)
# ---------------------------------------------------------------------------


def spctl_status() -> str | None:
    """'enabled' / 'disabled' for Gatekeeper assessments, or
    None when spctl cannot be read."""
    rc, out, _err = _mac_run(["spctl", "--status"], timeout=15)
    if rc != 0:
        return None
    lowered = (out or "").lower()
    if "enabled" in lowered:
        return "enabled"
    if "disabled" in lowered:
        return "disabled"
    return None


def fdesetup_status() -> str | None:
    """'on' / 'off' for FileVault, or None when fdesetup cannot
    be read."""
    rc, out, _err = _mac_run(["fdesetup", "status"], timeout=15)
    if rc != 0:
        return None
    lowered = (out or "").lower()
    if "filevault is on" in lowered:
        return "on"
    if "filevault is off" in lowered:
        return "off"
    return None


def firewall_state() -> bool | None:
    """Application-firewall global state, or None when it cannot
    be read. ``socketfilterfw --getglobalstate`` prints
    'Firewall is enabled. (State = 1)' / '... disabled. (State = 0)'."""
    rc, out, _err = _mac_run(
        ["/usr/libexec/ApplicationFirewall/socketfilterfw",
         "--getglobalstate"],
        timeout=15)
    if rc != 0:
        return None
    lowered = (out or "").lower()
    if "enabled" in lowered:
        return True
    if "disabled" in lowered:
        return False
    return None


def csrutil_status() -> str | None:
    """The SIP status line, or None when csrutil cannot be read."""
    rc, out, _err = _mac_run(["csrutil", "status"], timeout=15)
    if rc != 0:
        return None
    text = (out or "").strip().splitlines()
    return text[0].strip() if text else None


# ---------------------------------------------------------------------------
# Boot time — sysctl kern.boottime (+ uptime wording)
# ---------------------------------------------------------------------------


def _parse_boottime(text: str) -> datetime | None:
    """datetime from ``sysctl kern.boottime`` text:
    ``kern.boottime: { sec = 1764844800, usec = 0 } ...``."""
    match = re.search(r"sec\s*=\s*(\d+)", text or "")
    if match is None:
        return None
    try:
        return datetime.fromtimestamp(int(match.group(1)))
    except (ValueError, OSError, OverflowError):
        return None


def boottime() -> datetime | None:
    rc, out, _err = _mac_run(["sysctl", "kern.boottime"], timeout=15)
    if rc != 0:
        return None
    return _parse_boottime(out)


# ---------------------------------------------------------------------------
# Crash reports — ~/Library/Logs/DiagnosticReports (+ /Library/...)
# ---------------------------------------------------------------------------


def diagnostic_crashes(days: int) -> list[dict]:
    """[{name, when}] for crash reports (*.ips / *.crash) from
    the last `days` days, newest first. The file name carries
    the app: '<App>-YYYY-MM-DD-HHMMSS.ips'. No log parsing —
    the unified log needs a privileged query for old crashes,
    and the DiagnosticReports folder is the user-readable
    record."""
    import time as _time

    cutoff = _time.time() - days * 24 * 3600
    found: list[dict] = []
    for base in (Path.home() / "Library" / "Logs" / "DiagnosticReports",
                 Path("/Library/Logs/DiagnosticReports")):
        if not base.is_dir():
            continue
        for report in list(base.glob("*.ips")) + list(base.glob("*.crash")):
            try:
                mtime = report.stat().st_mtime
            except OSError:
                continue
            if mtime < cutoff:
                continue
            match = re.match(r"^(.+)-\d{4}-\d{2}-\d{2}-\d{6}",
                             report.name)
            name = match.group(1) if match else report.stem
            found.append({"name": name,
                          "when": datetime.fromtimestamp(mtime)})
    found.sort(key=lambda item: item["when"], reverse=True)
    return found


# ---------------------------------------------------------------------------
# Fonts — the standard macOS font directories
# ---------------------------------------------------------------------------


def font_names_mac() -> list[str]:
    """Installed font family names from the font directories
    (/System/Library/Fonts, /Library/Fonts, ~/Library/Fonts).
    File stems, de-duplicated — the closest macOS answer to the
    Windows Fonts registry key."""
    names: set[str] = set()
    for base in (Path("/System/Library/Fonts"),
                 Path("/Library/Fonts"),
                 Path.home() / "Library" / "Fonts"):
        if not base.is_dir():
            continue
        try:
            entries = list(base.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.suffix.lower() in (".ttf", ".otf", ".ttc", ".dfont"):
                names.add(entry.stem)
    return sorted(names, key=str.lower)


# ---------------------------------------------------------------------------
# Unified log — system_event_log on macOS
# ---------------------------------------------------------------------------


def log_show(level: str, hours: int, count: int) -> list[str] | None:
    """The last `count` lines of the unified log for the level.
    errors -> error/fault; warnings -> error/fault/default
    (the unified log has no distinct warning level — the
    closest stream, stated by the caller); all -> everything.
    hours 0 means the last 24 h. None when `log` cannot be read."""
    if level == "errors":
        predicate = ("(messageType == error) OR (messageType == fault)")
    elif level == "warnings":
        predicate = ("(messageType == error) OR (messageType == fault) "
                     "OR (messageType == default)")
    else:
        predicate = None
    args = ["log", "show", "--style", "syslog",
            "--last", f"{hours if hours > 0 else 24}h"]
    if predicate:
        args += ["--predicate", predicate]
    rc, out, _err = _mac_run(args, timeout=60)
    if rc != 0:
        return None
    lines = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
    return lines[-count:] if lines else []
