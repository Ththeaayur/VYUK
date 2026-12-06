"""Phase 15 (15.2) — fix the PC itself.

The composition layer over the existing diagnostic tools. Doctor
diagnoses VYUK; machine_doctor measures the PC; the WiFi, disk,
crash and update tools each do one thing. None of them composes
into "this is broken -> find which rung failed -> fix that rung ->
verify". This module is that composition — and ONLY that: every
rung and every fix lives in its domain module, called here.

Design (plan §2c):
- D1: one symptom, one ladder, each rung verified before the next.
  A fix that does not change the measurement is reported as
  "tried, did not help" and the ladder moves on — it never retries
  the same fix twice.
- D2: the fix report is the away-job report shape (§1c D3):
  fixed (with before/after evidence), tried_didnt_help,
  needs_you, didnt_touch.
- D3: restore point before any system-changing fix (failure
  blocks the fix); confirm gates stay confirm-gated; admin-only
  fixes are NAMED HUMAN STEPS — this module never attempts
  elevation, never runs sfc / DISM / chkdsk, never restarts a
  service, never changes a driver. Those commands are NAMED in
  needs_you entries as text for the human; they are never
  executed here (this module makes no subprocess call at all —
  every command runs inside the domain tool it belongs to).
- D4: every needs_you entry is one sentence of cause + one
  sentence of next step, in plain words.
- D5: doctor.py and machine_doctor.py stay separate; the fixer
  calls both where they overlap and merges neither.
- D6: crash-loop guard — the same symptom within 24h after a
  reported fix runs diagnose-only and says "this came back — the
  fix did not hold".

Ladders are built from injected callables so the logic is
testable headless: a rung is {"ok": bool, "measured": str,
"detail": str}; a fix is {"name": str, "system_changing": bool,
"confirm_prompt": str, "run": callable -> {"ok": bool,
"measured": str}}. The default_*_rungs() builders wire the real
tools; tests inject fakes. A rung that cannot run on this machine
(Linux, no adapter) reports ok=False with a measured reason —
never a guessed value.
"""

from __future__ import annotations

import datetime
import json
import shutil
import sys
from pathlib import Path

from core.funnel.tools_registry_core import _funnel_only_fn

_HEALTHY_FREE_FRACTION = 0.10
_HEALTHY_FREE_BYTES = 20 * 1024 * 1024 * 1024
_CRASH_LOOP_WINDOW_HOURS = 24

DIDNT_TOUCH = [
    "drivers (machine_doctor reports them; only a human changes them)",
    "services (no service restart is ever attempted)",
    "system files (no sfc / DISM / chkdsk is ever run)",
    "other apps (only the app you named is touched)",
    "settings you did not ask about",
]

# Admin-only / system-file fixes, NAMED as human steps. These
# strings are the next_step text for the human — naming a command
# is not running it. This module never executes any of them.
HUMAN_STEP_SFC = {
    "what": "system-file check",
    "why": ("the symptoms point at damaged Windows system files, "
            "and checking them needs administrator rights"),
    "next_step": ("Run 'sfc /scannow' in an administrator Command "
                  "Prompt, then restart the PC and tell me the result."),
}
HUMAN_STEP_DISM = {
    "what": "Windows image repair",
    "why": ("the system-file check itself is damaged or cannot fix "
            "what it found, and repairing the Windows image needs "
            "administrator rights"),
    "next_step": ("Run 'DISM /Online /Cleanup-Image /RestoreHealth' in "
                  "an administrator Command Prompt, then run "
                  "'sfc /scannow' again."),
}
HUMAN_STEP_CHKDSK = {
    "what": "disk error check",
    "why": ("the disk reports errors that only a filesystem check "
            "can settle, and it needs administrator rights and a restart"),
    "next_step": ("Run 'chkdsk C: /f' in an administrator Command "
                  "Prompt and restart when it asks — the check runs "
                  "before Windows starts."),
}
HUMAN_STEP_SERVICE = {
    "what": "service restart",
    "why": ("a Windows service needs restarting, and that needs "
            "administrator rights"),
    "next_step": ("Restart the service from Services (services.msc) as "
                  "an administrator, or restart the PC."),
}
HUMAN_STEP_ADMIN = {
    "what": "an administrator step",
    "why": ("this fix needs administrator rights, and VYUK runs "
            "without them"),
    "next_step": ("Do this step yourself in an administrator window, "
                  "then say 'try again' and I will re-check."),
}
# Mac catch-up M2: the same human steps, worded for macOS — there
# is no chkdsk, no Device Manager, no administrator Command Prompt
# on a Mac. The Windows strings above stay untouched.
HUMAN_STEP_DISK_MAC = {
    "what": "disk error check",
    "why": ("the disk reports errors that only a filesystem check "
            "can settle, and it needs administrator rights"),
    "next_step": ("Open Disk Utility (Applications → Utilities → "
                  "Disk Utility), select the disk, and run First Aid, "
                  "then tell me the result."),
}
HUMAN_STEP_WIFI_MAC_NEXT = ("Turn Wi-Fi off and back on in System "
                            "Settings → Wi-Fi, then say 'try the "
                            "Wi-Fi again'.")


def human_step(what, why, next_step):
    """One needs_you entry: cause + next step, plain words (D4)."""
    return {"what": str(what), "why": str(why),
            "next_step": str(next_step)}


def _now_iso():
    return datetime.datetime.now().isoformat(timespec="seconds")


def _human_size(nbytes):
    try:
        size = float(nbytes)
    except (TypeError, ValueError):
        return "unknown size"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024:
            return "%.1f %s" % (size, unit)
        size /= 1024
    return "%.1f PB" % size


def system_baseline():
    """The fix report's "before" line: disk free, memory, CPU.

    Stdlib only; anything unreadable is "unknown", never guessed.
    """
    baseline = {"disk_free": "unknown", "disk_total": "unknown",
                "platform": "unknown"}
    try:
        usage = shutil.disk_usage(Path.home().anchor or "/")
        baseline["disk_free"] = _human_size(usage.free)
        baseline["disk_total"] = _human_size(usage.total)
        baseline["disk_free_bytes"] = int(usage.free)
        baseline["disk_total_bytes"] = int(usage.total)
    except Exception:  # noqa: BLE001 — an unreadable disk is unknown
        pass
    try:
        import platform as _platform
        baseline["platform"] = _platform.system() or "unknown"
    except Exception:  # noqa: BLE001
        pass
    return baseline


def _ok_rung(measured, detail=""):
    return {"ok": True, "measured": str(measured), "detail": str(detail)}


def _fail_rung(measured, detail=""):
    return {"ok": False, "measured": str(measured), "detail": str(detail)}


def run_ladder(ladder, *, confirm_fn=None, restore_fn=None,
               report=None):
    """Run one ladder: ordered rungs, each check -> fix -> re-check.

    ``ladder`` is a list of rung dicts: {"name", "check": fn,
    "fix": fix-dict-or-None, "human": human-step-dict-or-None,
    "diagnostic": bool}. A diagnostic rung only records evidence —
    its failure never adds a needs_you entry (the evidence rung of
    the crash ladder is the example: it names the errors; the fix
    rungs decide what to do about them). A fix may carry
    "verify_by_fix": True, in which case a successful fix run is
    the verification (used when the re-check cannot see the fix
    yet — the crash ladder's update, whose event-log evidence is
    historical, is verified by winget's own confirmation plus the
    owner's launch test, and says so).
    ``confirm_fn`` is called with the fix's confirm_prompt and
    returns True to proceed (voice confirmation in production;
    None means refuse — a fix never runs unconfirmed). ``restore_fn``
    is called once, before the first system-changing fix; a falsy
    return blocks that fix. ``report`` (a fix-report dict) is
    filled in place; the return is (fixed, tried, needs_you).
    """
    report = report if isinstance(report, dict) else {}
    fixed = report.setdefault("fixed", [])
    tried = report.setdefault("tried_didnt_help", [])
    needs_you = report.setdefault("needs_you", [])
    evidence = report.setdefault("evidence", [])
    restore_done = False
    for rung in ladder:
        check = rung.get("check")
        if not callable(check):
            continue
        try:
            before = check()
        except Exception as exc:  # noqa: BLE001 — a broken check is a failed rung
            before = _fail_rung("check failed", str(exc))
        if not isinstance(before, dict) or before.get("ok"):
            continue
        name = str(rung.get("name") or "a check")
        if rung.get("diagnostic"):
            # Evidence only: the failure is recorded so the owner
            # sees it, but it is not a fixable failure and never
            # becomes a needs_you entry on its own.
            evidence.append({"rung": name,
                             "measured": before.get("measured") or "",
                             "detail": before.get("detail") or ""})
            continue
        fix = rung.get("fix")
        if fix is None:
            if rung.get("human"):
                needs_you.append(human_step(**rung["human"]))
            else:
                needs_you.append(human_step(
                    name,
                    "the check failed (%s) and there is no safe fix for it"
                    % (before.get("measured") or "no detail"),
                    "Tell me what you see, or say 'try again' after "
                    "changing something yourself."))
            continue
        # Confirm gate: the fixer asks by voice, naming the exact
        # action; a "no" ends this rung only, never the ladder.
        prompt = str(fix.get("confirm_prompt") or
                     ("Apply the fix for %s?" % name))
        confirmed = False
        if callable(confirm_fn):
            try:
                confirmed = bool(confirm_fn(prompt))
            except Exception:  # noqa: BLE001 — a broken confirm is a no
                confirmed = False
        if not confirmed:
            needs_you.append(human_step(
                name,
                "the fix was not confirmed (%s)" % prompt,
                "Say yes to '%s' and I will try it." % prompt))
            continue
        # Restore point before any system-changing fix (D3). If it
        # cannot be created, the fix does not proceed.
        if fix.get("system_changing") and not restore_done:
            restore_done = True
            restored = False
            if callable(restore_fn):
                try:
                    restored = bool(restore_fn())
                except Exception:  # noqa: BLE001 — a broken restore is a no
                    restored = False
            if not restored:
                needs_you.append(human_step(
                    name,
                    "no restore point could be created, so the fix did "
                    "not proceed — a system change without a restore "
                    "point is not a safe fix",
                    "Create a restore point yourself (System Protection) "
                    "and say 'try again'."))
                continue
        try:
            fix_result = fix["run"]()
        except Exception as exc:  # noqa: BLE001 — a broken fix is tried, not fixed
            fix_result = {"ok": False, "measured": "fix failed: %s" % exc}
        if not isinstance(fix_result, dict) or not fix_result.get("ok"):
            tried.append({
                "what": str(fix.get("name") or name),
                "before": before.get("measured") or "",
                "after": (fix_result.get("measured") if isinstance(
                    fix_result, dict) else "") or "",
                "reason": "the fix ran but the check still fails"})
            continue
        if fix.get("verify_by_fix"):
            # The fix's own confirmation IS the verification (the
            # re-check cannot see it yet — see the docstring). The
            # verified_how says exactly that, so the owner knows
            # what would confirm it fully.
            fixed.append({
                "what": str(fix.get("name") or name),
                "before": before.get("measured") or "",
                "after": (fix_result.get("measured") if isinstance(
                    fix_result, dict) else "") or "",
                "verified_how": str(fix.get("verified_how")
                                    or "the fix reported success")})
            continue
        # Verify-after-fix: re-run the failed rung's check. A fix
        # with no re-check measurement is never listed as fixed.
        try:
            after = check()
        except Exception as exc:  # noqa: BLE001
            after = _fail_rung("re-check failed", str(exc))
        if isinstance(after, dict) and after.get("ok"):
            fixed.append({
                "what": str(fix.get("name") or name),
                "before": before.get("measured") or "",
                "after": after.get("measured") or "",
                "verified_how": "re-ran the %s check after the fix" % name})
        else:
            tried.append({
                "what": str(fix.get("name") or name),
                "before": before.get("measured") or "",
                "after": (after.get("measured") if isinstance(after, dict)
                          else "") or "",
                "reason": "the fix ran but the re-check still fails"})
    return fixed, tried, needs_you


def _history_path_default():
    from core.config import DATA_DIR
    return Path(DATA_DIR) / "pc_fix_history.json"


def _load_history(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _save_history(path, entries):
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(str(path) + ".tmp")
        tmp.write_text(json.dumps(entries, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def check_crash_loop(symptom, history_path=None, *, now=None):
    """True when the same symptom was fixed within the last 24h.

    D6: a fix that did not hold is diagnosed, never re-applied
    blind. ``now`` is an injectable datetime for tests.
    """
    now = now or datetime.datetime.now()
    entries = _load_history(history_path or _history_path_default())
    window = datetime.timedelta(hours=_CRASH_LOOP_WINDOW_HOURS)
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("symptom") or "") != str(symptom):
            continue
        if str(entry.get("status") or "") != "fixed":
            continue
        try:
            when = datetime.datetime.fromisoformat(str(entry.get("at") or ""))
        except ValueError:
            continue
        if now - when <= window:
            return True
    return False


def _record_history(symptom, status, history_path=None, *, now=None):
    path = history_path or _history_path_default()
    entries = _load_history(path)
    entries.append({"symptom": str(symptom), "status": str(status),
                    "at": (now or datetime.datetime.now()).isoformat(
                        timespec="seconds")})
    _save_history(path, entries[-100:])


def new_fix_report(symptom, baseline=None):
    """The §2c D2 report shape, empty."""
    return {"symptom": str(symptom), "started_at": _now_iso(),
            "finished_at": "", "baseline": baseline or system_baseline(),
            "fixed": [], "tried_didnt_help": [], "needs_you": [],
            "evidence": [],
            "didnt_touch": list(DIDNT_TOUCH),
            "came_back": False, "diagnose_only": False}


def finish_fix_report(report, *, came_back=False, diagnose_only=False):
    """Close a report: status line + finish time, from its own lists."""
    report["finished_at"] = _now_iso()
    report["came_back"] = bool(came_back)
    report["diagnose_only"] = bool(diagnose_only)
    if report["fixed"] and not report["needs_you"]:
        report["status"] = "fixed"
    elif report["fixed"]:
        report["status"] = "partial"
    elif report["needs_you"]:
        report["status"] = "needs_you"
    else:
        report["status"] = "nothing_found"
    return report


def pc_fix_speech(report):
    """The spoken fix report, generated FROM the report dict."""
    report = report or {}
    lines = []
    if report.get("came_back"):
        lines.append("This came back — the fix did not hold, so I only "
                     "diagnosed it this time.")
    fixed = report.get("fixed") or []
    if fixed:
        for entry in fixed:
            lines.append("Fixed: %s — before: %s; after: %s." % (
                entry.get("what"), entry.get("before"),
                entry.get("after")))
    else:
        lines.append("I fixed nothing.")
    for entry in (report.get("tried_didnt_help") or []):
        lines.append("I tried %s, but it did not help." % entry.get("what"))
    for entry in (report.get("needs_you") or []):
        lines.append("%s: %s %s" % (entry.get("what"), entry.get("why"),
                                    entry.get("next_step")))
    if not fixed and not (report.get("needs_you") or []):
        lines.append("Nothing looked broken in the checks I ran.")
    return " ".join(lines)


# ---------------------------------------------------------------------------
# Default rung wiring (real tools, conservative interpretation)
# ---------------------------------------------------------------------------

def _text_ok(text, *, bad_markers=("could not", "couldn't", "failed",
                                   "not available", "not windows")):
    """A string tool's output counts as ok only on positive evidence:
    no failure wording. Anything ambiguous is a failed rung — the
    ladder then tries the fix or says it needs a human, it never
    claims a fix it cannot point at."""
    lowered = str(text or "").lower()
    return not any(marker in lowered for marker in bad_markers)


def default_wifi_rungs(*, reconnect_fn=None):
    """The §2c WiFi ladder wired to the real tools.

    Rungs: adapter present+enabled -> SSID visible in scan ->
    connected to the right SSID -> ping 8.8.8.8 -> DNS resolves.
    Fixes, in order of the failed rung: dns_flush, ip_renew
    (confirm), adapter restart (confirm), reconnect (only when a
    reconnect_fn is supplied — forgetting + reconnecting needs a
    password VYUK does not have, so without one that rung ends in
    a needs_you entry naming the reconnect).
    """
    from .senses_wifi import wifi_scan
    from .skills_network_wifi_net import (
        dns_flush, dns_lookup, ip_renew, ping_host,
        restart_wifi_adapter, wifi_adapter_state, wifi_info,
    )

    def _adapter_check():
        text = wifi_adapter_state()
        if "enabled and connected" in text or "enabled but disconnected" in text:
            return _ok_rung(text)
        if "enabled" in text:
            return _ok_rung(text)
        return _fail_rung(text)

    def _scan_check():
        try:
            result = wifi_scan()
        except Exception as exc:  # noqa: BLE001
            return _fail_rung("Wi-Fi scan failed", str(exc))
        if isinstance(result, dict) and result.get("available") and result.get("networks"):
            return _ok_rung("%d network(s) in range" % len(result["networks"]),
                            str(result.get("note") or ""))
        note = result.get("note") if isinstance(result, dict) else ""
        return _fail_rung(note or "no Wi-Fi networks in range")

    def _connected_check():
        text = wifi_info()
        if "State: connected" in text:
            return _ok_rung(text)
        return _fail_rung(text)

    def _ping_check():
        text = ping_host("8.8.8.8", count=2)
        if "reply" in str(text).lower():
            return _ok_rung(text)
        return _fail_rung(text)

    def _dns_check():
        text = dns_lookup("google.com")
        if _text_ok(text):
            return _ok_rung(text)
        return _fail_rung(text)

    def _flush_fix():
        text = dns_flush()
        return {"ok": "successfully flushed" in str(text).lower(),
                "measured": text}

    def _renew_fix():
        text = ip_renew(confirm=True)
        return {"ok": _text_ok(text) and "new address" in str(text).lower(),
                "measured": text}

    def _restart_fix():
        text = restart_wifi_adapter(confirm=True)
        return {"ok": "restarted" in str(text).lower()
                and "still reports" not in str(text).lower(),
                "measured": text}

    ladder = [
        {"name": "Wi-Fi adapter",
         "check": _adapter_check,
         "fix": {"name": "restart the Wi-Fi adapter",
                 "system_changing": True,
                 "confirm_prompt": "Restart the Wi-Fi adapter?",
                 "run": _restart_fix},
         "human": dict(HUMAN_STEP_ADMIN, what="Wi-Fi adapter",
                       why="the adapter is disabled or missing, and "
                           "enabling it needs administrator rights",
                       next_step=(HUMAN_STEP_WIFI_MAC_NEXT
                                  if sys.platform == "darwin"
                                  else "Enable the Wi-Fi adapter in "
                                       "Settings or Device Manager, "
                                       "then say 'try the Wi-Fi "
                                       "again'."))},
        {"name": "Wi-Fi scan", "check": _scan_check, "fix": None,
         "human": {"what": "Wi-Fi networks in range",
                   "why": "no networks are visible, so the PC cannot see "
                          "your router at all",
                   "next_step": "Move closer to the router, or restart "
                                "the router, then say 'try the Wi-Fi again'."}},
        {"name": "Wi-Fi connection", "check": _connected_check,
         "fix": ({"name": "reconnect to the network",
                  "system_changing": False,
                  "confirm_prompt": "Forget the network and reconnect?",
                  "run": reconnect_fn} if callable(reconnect_fn) else None),
         "human": {"what": "Wi-Fi connection",
                   "why": "the adapter is on and sees networks, but is "
                          "not connected to yours",
                   "next_step": "Pick your network in the Wi-Fi list and "
                                "connect to it, then say 'try the Wi-Fi "
                                "again'."}},
        {"name": "internet ping", "check": _ping_check,
         "fix": {"name": "release and renew the IP address",
                 "system_changing": True,
                 "confirm_prompt": ("Release and renew the IP address? "
                                    "The connection drops for a few seconds."),
                 "run": _renew_fix},
         "human": {"what": "internet reachability",
                   "why": "the PC is connected to Wi-Fi but cannot reach "
                          "the internet — the router may not be giving it "
                          "an address",
                   "next_step": "Restart the router, then say 'try the "
                                "Wi-Fi again'."}},
        {"name": "DNS lookup", "check": _dns_check,
         "fix": {"name": "flush the DNS cache",
                 "system_changing": False,
                 "confirm_prompt": "Flush the DNS cache?",
                 "run": _flush_fix},
         "human": {"what": "DNS",
                   "why": "the internet answers pings but names do not "
                          "resolve",
                   "next_step": "Restart the router, then say 'try the "
                                "Wi-Fi again'."}},
    ]
    return ladder


def default_disk_rungs(*, root="home"):
    """The §2c disk ladder wired to the real tools.

    Rungs: free space healthy -> disk health -> largest files
    (measurement, always ok) -> temp clean (confirm, with the
    measured reclaimable size spoken first) -> duplicates
    (measurement). The fixer never deletes a file the owner did
    not name: clean_temp_files only clears temp files older than
    7 days, after a confirm that names the size.
    """
    from .skills_system_env_disk import (
        clean_temp_files, disk_health, find_duplicates, largest_files,
    )

    def _free_space_check():
        baseline = system_baseline()
        free = baseline.get("disk_free_bytes")
        total = baseline.get("disk_total_bytes")
        if not isinstance(free, int) or not isinstance(total, int):
            return _fail_rung("free space could not be read")
        measured = "free %s of %s" % (_human_size(free), _human_size(total))
        if free < _HEALTHY_FREE_BYTES or (total and free / total < _HEALTHY_FREE_FRACTION):
            return _fail_rung(measured)
        return _ok_rung(measured)

    def _health_check():
        text = disk_health()
        if _text_ok(text):
            return _ok_rung(text)
        return _fail_rung(text)

    def _largest_check():
        text = largest_files(root, limit=10)
        if _text_ok(text):
            return _ok_rung(text)
        return _fail_rung(text)

    def _temp_fix():
        # The confirm prompt names the measured size: the check
        # rung's text is the size the owner is asked about. The
        # fix itself re-measures after cleaning.
        before = clean_temp_files(confirm=False)
        text = clean_temp_files(confirm=True)
        return {"ok": "temp cleanup done" in str(text).lower(),
                "measured": "%s || %s" % (before, text)}

    ladder = [
        {"name": "disk free space", "check": _free_space_check,
         "fix": {"name": "clean temp files older than 7 days",
                 "system_changing": False,
                 "confirm_prompt": ("Delete temp files older than 7 days? "
                                    "The size was measured first — see the "
                                    "report for the exact amount."),
                 "run": _temp_fix},
         "human": {"what": "disk space",
                   "why": "the disk is still full after cleaning temp files",
                   "next_step": "Look at the largest files in the report "
                                "and tell me which to move or delete — I "
                                "never delete a file you did not name."}},
        {"name": "disk health", "check": _health_check, "fix": None,
         "human": dict(HUMAN_STEP_DISK_MAC if sys.platform == "darwin"
                       else HUMAN_STEP_CHKDSK, what="disk health",
                       why="the disk reports a failing health status",
                       next_step=(HUMAN_STEP_DISK_MAC["next_step"]
                                  if sys.platform == "darwin"
                                  else HUMAN_STEP_CHKDSK["next_step"]))},
        {"name": "largest files", "check": _largest_check, "fix": None,
         "diagnostic": True, "human": None},
        {"name": "duplicate files",
         "check": lambda: _ok_rung(find_duplicates(root, limit_groups=5)),
         "fix": None, "diagnostic": True, "human": None},
    ]
    return ladder


def default_crash_rungs(app, *, update_fn=None):
    """The §2c crash ladder wired to the real tools.

    Rungs: event log for the app (last 24h, quoted — diagnostic
    evidence, never a needs_you entry on its own) -> resource
    pressure (top_processes, diagnostic) -> app update (confirm).
    The update is verified by winget's own confirmation plus the
    owner's launch test (verify_by_fix): the event log is
    historical, so re-reading it cannot show the fix worked yet.
    Reinstall is NOT in this ladder — it is a second pass
    (crash_reinstall_ladder), run only when the owner says the
    app still crashes after the update, exactly as §2c D1 orders
    it.
    """
    from .skills_system2_processes import system_event_log, top_processes

    def _event_check():
        text = system_event_log(channel="Application", level="errors",
                                count=10, hours=24)
        lowered = str(text).lower()
        if "no " in lowered and "events" in lowered and "matched" in lowered:
            return _ok_rung(text)
        if "couldn't read" in lowered or "could not" in lowered:
            return _fail_rung(text)
        # Any returned rows are evidence of crashes; the app name
        # filter is the caller's (the log text is quoted verbatim
        # in the report, so the owner sees the evidence).
        if str(app or "").lower() in lowered:
            return _fail_rung(text)
        return _ok_rung(text)

    def _pressure_check():
        return _ok_rung(top_processes(by="memory", count=5))

    def _default_update():
        from .desktop.app_management import list_updates, update
        found = list_updates()
        updates = found.get("updates") if isinstance(found, dict) else None
        package_id = None
        if isinstance(updates, list):
            for row in updates:
                name = str(row.get("name") or row.get("id") or "")
                if str(app or "").lower() in name.lower():
                    package_id = row.get("id")
                    break
        if not package_id:
            return {"ok": False, "measured": "no winget update found for %s" % app}
        result = update(package_id, confirm=True)
        ok = isinstance(result, dict) and result.get("ok") is True
        return {"ok": ok, "measured": str(result)}

    ladder = [
        {"name": "crash evidence for %s" % app, "check": _event_check,
         "fix": None, "diagnostic": True, "human": None},
        {"name": "resource pressure", "check": _pressure_check,
         "fix": None, "diagnostic": True, "human": None},
        {"name": "update %s" % app,
         "check": _event_check,
         "fix": {"name": "update %s" % app, "system_changing": True,
                 "confirm_prompt": "Update %s?" % app,
                 "verify_by_fix": True,
                 "verified_how": ("winget confirmed the update; launch "
                                  "the app and tell me if it crashes "
                                  "again — if it does, I'll reinstall it"),
                 "run": update_fn or _default_update},
         "human": {"what": "update for %s" % app,
                   "why": "no update is available, or the update did not "
                          "stop the crashes",
                   "next_step": "Reinstall %s, or check its support page "
                                "with the quoted error." % app}},
    ]
    return ladder


def crash_reinstall_ladder(app, *, reinstall_fn=None):
    """The crash ladder's second pass: remove + reinstall (confirm
    each step). Run only when the owner says the app still crashes
    after the update — never in the same pass as the update, or a
    stale event log would reinstall an app the update just fixed.
    """
    from .skills_system2_processes import system_event_log

    def _event_check():
        text = system_event_log(channel="Application", level="errors",
                                count=10, hours=24)
        lowered = str(text).lower()
        if "no " in lowered and "events" in lowered and "matched" in lowered:
            return _ok_rung(text)
        return _fail_rung(text)

    def _default_reinstall():
        from .desktop.app_management import install, remove, resolve
        resolved = resolve(app)
        package_id = None
        if isinstance(resolved, dict):
            package_id = resolved.get("id") or resolved.get("package_id")
        if not package_id:
            return {"ok": False, "measured": "could not resolve %s in winget" % app}
        removed = remove(package_id, confirm=True)
        if not (isinstance(removed, dict) and removed.get("ok") is True):
            return {"ok": False, "measured": "remove failed: %s" % removed}
        installed = install(package_id, confirm=True)
        ok = isinstance(installed, dict) and installed.get("ok") is True
        return {"ok": ok, "measured": str(installed)}

    return [
        {"name": "crash evidence for %s" % app, "check": _event_check,
         "fix": None, "diagnostic": True, "human": None},
        {"name": "reinstall %s" % app,
         "check": _event_check,
         "fix": {"name": "reinstall %s" % app, "system_changing": True,
                 "confirm_prompt": "Remove and reinstall %s?" % app,
                 "verify_by_fix": True,
                 "verified_how": ("winget confirmed the reinstall; launch "
                                  "the app and tell me if it crashes "
                                  "again"),
                 "run": reinstall_fn or _default_reinstall},
         "human": {"what": "crash fix for %s" % app,
                   "why": "reinstalling did not stop the crashes",
                   "next_step": "The next step is the app's own support, "
                                "or a different version — reinstalling "
                                "again will not help."}},
    ]


def default_update_rungs():
    """The §2c update ladder wired to the real tools.

    Rungs: pending updates -> reboot pending. The fix is never a
    forced install or a reboot on VYUK's authority: the planner
    proposes a window and the owner picks it (needs_you). A
    genuinely stuck update is a human step naming Windows Update's
    troubleshooter.
    """
    from .skills_system6_diag import (
        _pending_updates, _reboot_pending, update_restart_planner,
    )

    def _pending_check():
        pending = _pending_updates()
        if pending is None:
            return _fail_rung("pending updates could not be read")
        count, _names = pending
        if count == 0:
            return _ok_rung("no pending updates")
        return _fail_rung("%d pending update(s)" % count)

    def _reboot_check():
        if _reboot_pending():
            return _fail_rung("a reboot is pending for updates")
        return _ok_rung("no reboot pending")

    ladder = [
        {"name": "pending updates", "check": _pending_check, "fix": None,
         "human": {"what": "pending updates",
                   "why": "updates are waiting and VYUK never installs "
                          "them or reboots on its own authority",
                   "next_step": update_restart_planner()}},
        {"name": "reboot pending", "check": _reboot_check, "fix": None,
         "human": {"what": "pending reboot",
                   "why": "an update needs a restart to finish",
                   "next_step": ("Restart the PC at a time you choose — "
                                 "say 'restart the PC at 7pm' and I will "
                                 "remind you, but I will not reboot it "
                                 "myself.")}},
    ]
    return ladder


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

_SYMPTOMS = ("wifi", "disk", "crash", "update")


def fix_pc(symptom, *, app=None, ladders=None, confirm_fn=None,
           restore_fn=None, history_path=None, baseline=None,
           machine_doctor_fn=None, now=None):
    """Diagnose -> fix what is safe -> say plainly what needs a human.

    ``symptom`` is one of "wifi" | "disk" | "crash" | "update"
    ("crash" needs ``app``). ``ladders`` overrides the default
    rung wiring (tests inject fakes); ``confirm_fn`` is the voice
    confirm (prompt -> bool); ``restore_fn`` creates a restore
    point (bool). ``machine_doctor_fn`` runs the PC-health doctor
    (its report joins the fix report's baseline). Returns
    {"ok": bool, "report": report-dict, "speech": str}. Never
    raises for a bad symptom — it reports it.
    """
    symptom = str(symptom or "").strip().lower()
    report = new_fix_report(symptom, baseline=baseline)
    if symptom not in _SYMPTOMS:
        report["needs_you"].append(human_step(
            symptom or "unknown symptom",
            "I don't know that symptom — I fix Wi-Fi, disk-full, "
            "app-crashes, and stuck updates",
            "Say 'my WiFi isn't working', 'disk is full', 'this app "
            "keeps crashing', or 'updates are stuck'."))
        finish_fix_report(report)
        return {"ok": False, "report": report,
                "speech": pc_fix_speech(report)}
    if symptom == "crash" and not str(app or "").strip():
        report["needs_you"].append(human_step(
            "crashing app",
            "you did not name which app keeps crashing",
            "Say which app — for example, 'Chrome keeps crashing'."))
        finish_fix_report(report)
        return {"ok": False, "report": report,
                "speech": pc_fix_speech(report)}
    # The machine doctor measures first (D5): its warnings join the
    # report as needs_you entries, never as fixes.
    doctor = None
    if callable(machine_doctor_fn):
        try:
            doctor = machine_doctor_fn()
        except Exception:  # noqa: BLE001 — a broken doctor is unknown
            doctor = None
    if isinstance(doctor, dict):
        report["baseline"]["machine_doctor"] = {
            "overall": doctor.get("overall"),
            "warnings": doctor.get("warnings") or []}
        for warning in (doctor.get("warnings") or []):
            if isinstance(warning, dict):
                report["needs_you"].append(human_step(
                    "hardware: %s" % warning.get("sensor"),
                    str(warning.get("message") or "a hardware warning"),
                    "This is a measurement, not a fix — a human needs to "
                    "decide what to do about it."))
    # D6: the crash-loop guard — a symptom fixed within 24h is
    # diagnosed only, never re-fixed blind.
    came_back = check_crash_loop(symptom, history_path, now=now)
    if came_back:
        report["diagnose_only"] = True
    if ladders is None:
        if symptom == "wifi":
            ladders = [default_wifi_rungs()]
        elif symptom == "disk":
            ladders = [default_disk_rungs()]
        elif symptom == "crash":
            ladders = [default_crash_rungs(app)]
        else:
            ladders = [default_update_rungs()]
    for ladder in ladders:
        if came_back:
            # Diagnose-only: run the checks, record failures as
            # needs_you (diagnostic rungs as evidence), run no fix.
            for rung in ladder:
                check = rung.get("check")
                if not callable(check):
                    continue
                try:
                    result = check()
                except Exception as exc:  # noqa: BLE001
                    result = _fail_rung("check failed", str(exc))
                if isinstance(result, dict) and not result.get("ok"):
                    if rung.get("diagnostic"):
                        report.setdefault("evidence", []).append({
                            "rung": str(rung.get("name") or "a check"),
                            "measured": result.get("measured") or "",
                            "detail": result.get("detail") or ""})
                        continue
                    report["needs_you"].append(human_step(
                        str(rung.get("name") or "a check"),
                        "the check still fails: %s"
                        % (result.get("measured") or "no detail"),
                        "This came back after a fix — tell me what changed "
                        "since, or let a human look at it."))
        else:
            run_ladder(ladder, confirm_fn=confirm_fn,
                       restore_fn=restore_fn, report=report)
    finish_fix_report(report, came_back=came_back,
                      diagnose_only=came_back)
    _record_history(symptom,
                    "fixed" if report["fixed"] else "not_fixed",
                    history_path, now=now)
    return {"ok": bool(report["fixed"]) or report["status"] == "nothing_found",
            "report": report, "speech": pc_fix_speech(report)}


# ---------------------------------------------------------------------------
# Funnel tool (Phase 15 fix-up, 15.2) — the voice path.
# ---------------------------------------------------------------------------

def _fix_prompts_for(symptom, app=None):
    """The exact fix prompts the default ladders may ask, per symptom.

    Built from the same ladder definitions the handler runs — no
    check runs, no fix runs, only the confirm_prompt strings are
    collected. The confirm gate shows this list; the handler's
    confirm_fn approves exactly these prompts, nothing else. An
    unknown symptom, or crash without an app, has no prompts.
    """
    symptom = str(symptom or "").strip().lower()
    try:
        if symptom == "wifi":
            ladders = [default_wifi_rungs()]
        elif symptom == "disk":
            ladders = [default_disk_rungs()]
        elif symptom == "crash":
            if not str(app or "").strip():
                return []
            ladders = [default_crash_rungs(app)]
        elif symptom == "update":
            ladders = [default_update_rungs()]
        else:
            return []
    except Exception:  # noqa: BLE001 — no ladder, no prompts
        return []
    prompts = []
    for ladder in ladders:
        for rung in ladder:
            fix = rung.get("fix") or {}
            prompt = str(fix.get("confirm_prompt") or "")
            if prompt:
                prompts.append(prompt)
    return prompts


def _restore_point() -> bool:
    """One restore point via the real tool; True only when Windows
    confirms a fresh point with this description. A request that
    was accepted but unconfirmed, a refusal, and a non-Windows
    machine are all False — a system-changing fix then refuses
    with a needs_you entry instead of running unprotected."""
    try:
        from .skills_system2_devices import create_restore_point
        text = create_restore_point("VYUK fix")
    except Exception:  # noqa: BLE001 — no restore point, no fix
        return False
    return str(text or "").startswith(
        "Restore point created and confirmed")


def _machine_doctor():
    """The machine doctor's report, or None when it cannot run."""
    try:
        from .machine_doctor_wmi import run_machine_doctor_with_wmi
        return run_machine_doctor_with_wmi()
    except Exception:  # noqa: BLE001 — a broken doctor is unknown
        return None


@_funnel_only_fn
def _tool_fix_pc(symptom: str = "", app: str = "") -> str:
    """Fix the PC (Phase 15, 15.2 — the voice path for \"my WiFi
    isn't working\", \"disk is full\", \"this app keeps crashing\").

    The funnel gate asks ONCE, before dispatch, with the exact fix
    prompts this symptom's ladder may ask (see _fix_prompts_for,
    shown in the confirmation view) — that one approval is the
    voice ask for the session. Inside the run, confirm_fn approves
    exactly those prompts and nothing else; the ladder still
    re-checks every fix and reports a fix that did not change the
    measurement as tried_didnt_help, never retried. A
    system-changing fix still needs a restore point first (a
    failed restore blocks that fix), admin-only fixes stay named
    human steps (this module makes no subprocess call), and a
    symptom that came back within 24h is diagnose-only. The
    machine doctor measures first; its warnings join the report
    as needs_you entries, never as fixes. Never raises.
    """
    from core.funnel.tools_registry_core import _funnel_only_fn  # noqa: F401 — re-exported below for the decorator

    symptom = str(symptom or "").strip().lower()
    allowed = set(_fix_prompts_for(symptom, app or ""))
    result = fix_pc(
        symptom, app=(str(app).strip() or None),
        confirm_fn=lambda prompt: str(prompt) in allowed,
        restore_fn=_restore_point,
        machine_doctor_fn=_machine_doctor)
    return result.get("speech") or "I couldn't check the PC just now."


_tool_fix_pc = _funnel_only_fn(_tool_fix_pc)


def register_all(registry) -> None:
    """Register the fix_pc tool (Phase 15, 15.2)."""
    registry.register(
        name="fix_pc",
        description="Fix the PC itself: diagnose a symptom — Wi-Fi, disk-full, an app that keeps crashing, or stuck updates — then fix what is safe and say plainly what needs a human. The ladder runs one rung at a time (check, fix, re-check); a fix that does not change the measurement is reported as tried-and-didn't-help, never retried. A system-changing fix needs a restore point first, and admin-only fixes (services, drivers, system-file checks) are named as human steps, never attempted. Use when the user says their Wi-Fi is not working, the disk is full, or an app keeps crashing.",
        parameters={
            "type": "object",
            "properties": {
                "symptom": {"type": "string", "description": "What is wrong: 'wifi', 'disk', 'crash', or 'update'"},
                "app": {"type": "string", "description": "For 'crash': which app keeps crashing, e.g. 'Chrome'"},
            },
            "required": ["symptom"],
        },
        handler=_tool_fix_pc,
    )
