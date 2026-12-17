import csv
import io
import time
# INTENTIONAL: cross-part names imported from the helpers module
# (bare-name rule, §2 P3) — these resolve in the defining
# module's globals, not the facade's.
from .skills_system2_helpers import (
    _NOT_WINDOWS,
    _is_windows,
    _ps_structured,
    _run,
    _tail,
)
# Mac Phase 6 Group D: the darwin branches route through the shared
# Mac seam (core/skills_mac.py) — launchctl for scheduled jobs,
# lpstat/lpoptions for printers, scutil for VPN, pmset for the
# screen timeout. Restore points have no macOS equivalent.
from .skills_mac import (
    _is_macos,
    _mac_refusal,
    launchctl_disable,
    launchctl_enable,
    launchctl_job_state,
    launchctl_kickstart,
    launchctl_list,
    lpstat_printers,
    lpoptions_default,
    pmset_custom,
    pmset_set,
    scutil_nc_list,
    scutil_nc_start,
    scutil_nc_stop,
)


# ---------------------------------------------------------------------------
# RESTORE POINTS
# ---------------------------------------------------------------------------


def _clean_restore_description(text) -> str:
    """Sanitise a restore-point description for safe embedding in a
    PowerShell single-quoted string: quotes, backtick, dollar and every
    control character are stripped (so nothing can break out of the
    string or trigger interpolation), whitespace is collapsed and the
    result is capped at 200 characters."""
    raw = str(text or "")
    cleaned = "".join(
        ch for ch in raw
        if ch not in "\"'`$" and (ch.isprintable() or ch == " "))
    cleaned = " ".join(cleaned.split())[:200].strip()
    return cleaned or "VYUK restore point"


def _newest_restore_point() -> tuple[str, float] | None:
    """(description, created-epoch) of the newest restore point, or
    None when the list can't be read or holds no points. The
    CreationDate arrives as a WMI datetime string
    ('yyyyMMddHHmmss.ffffff+offset') — parsed positionally from its
    digit prefix, never from a localised label."""
    command = (
        "Get-ComputerRestorePoint | "
        "Sort-Object CreationDate -Descending | Select-Object -First 1 | "
        "ForEach-Object { $_.Description + [char]0x1f + $_.CreationDate }"
    )
    rc, rows, _err = _ps_structured(command, timeout=60)
    if rc != 0 or not rows or len(rows[0]) < 2:
        return None
    desc = rows[0][0].strip()
    digits = "".join(ch for ch in rows[0][1] if ch.isdigit())[:14]
    if len(digits) < 14:
        return None
    try:
        import datetime

        created = datetime.datetime.strptime(
            digits, "%Y%m%d%H%M%S").timestamp()
    except ValueError:
        return None
    return desc, created


def create_restore_point(description: str = "VYUK restore point",
                         cancel_token=None, confirm: bool = False) -> str:
    """Create a Windows system restore point (needs an admin context).

    B-14: creating one needs confirm=true in-handler — it is a
    system-level change, and a direct handler call must not run it
    unchecked.

    B20: ``cancel_token`` ends the Checkpoint-Computer run
    promptly on Stop; a cancelled run returns the cancelled
    DICT (a string return would wrap as success). Whether a
    point was actually created when stopped is unknown — the
    message says to check the restore-point list, never a
    claim either way.

    Mac: refused — macOS has no System Restore. Time Machine
    keeps file backups (and ``tmutil snapshot`` makes a local
    snapshot), but neither rolls the system, drivers and
    registry back the way a restore point does, so there is
    nothing here to create.
    """
    desc = _clean_restore_description(description)
    if not confirm:
        return ("Creating a restore point needs the user's OK in VYUK's window - it "
                "changes system state. Say yes to confirm it in VYUK's window.")
    if _is_macos():
        return _mac_refusal(
            "System restore points",
            "macOS has no System Restore. Time Machine keeps file "
            "backups, but it does not roll the system back the way "
            "a restore point does, so there is no restore point "
            "here to create.")
    if not _is_windows():
        return f"Restore points are a Windows feature — {_NOT_WINDOWS}"
    command = f"Checkpoint-Computer -Description '{desc}'"
    started = time.time()
    rc, out, err = _run(["powershell", "-NoProfile", "-Command", command],
                        timeout=180, cancel_token=cancel_token)
    if rc == -3:
        from .funnel.tool_result import cancelled_result
        return cancelled_result(
            f"Creating the restore point '{desc}' was cancelled at "
            "the user's request while it was still running — "
            "whether a point was created is unknown, so check "
            "the restore-point list before relying on one.")
    if rc == 0:
        # Verify (audit m8): Checkpoint-Computer's exit code alone is
        # the request being accepted — confirm a point carrying this
        # description actually appeared at the top of the list.
        newest = _newest_restore_point()
        if newest is not None:
            seen_desc, seen_at = newest
            # B-26: the old 300 s slack accepted a point created up
            # to 5 minutes BEFORE the call (e.g. a manual one, or a
            # same-minute timestamped description). A few seconds
            # covers real clock skew; anything older is not this
            # call's point.
            fresh = seen_at >= started - 5  # slack for clock skew
            if fresh and seen_desc.strip().lower() == desc.lower():
                return (f"Restore point created and confirmed: '{desc}' "
                        "(it's the newest point in the list).")
        return (f"Restore point requested: '{desc}' — Checkpoint-Computer "
                "reported success, but I couldn't confirm a new point "
                "with that description in the restore-point list "
                "afterwards, so treat the creation as unconfirmed.")
    detail = _tail(err or out) or "Checkpoint-Computer failed."
    lowered = detail.lower()
    if ("access" in lowered and "denied" in lowered) or "0x80041003" in lowered \
            or "permission" in lowered or "elevat" in lowered \
            or "administrator" in lowered:
        return ("Couldn't create the restore point — it needs an "
                "elevated/admin context, which VYUK isn't running in. "
                f"Windows said: {detail}")
    if "already been created" in lowered or "24 hours" in lowered \
            or "0x800423f7" in lowered:
        return ("Couldn't create the restore point — Windows only allows "
                "one restore point per 24 hours and one was already made "
                f"in that window. Windows said: {detail}")
    return f"Couldn't create the restore point: {detail}"


# ---------------------------------------------------------------------------
# SCHEDULED TASKS
# ---------------------------------------------------------------------------


def _query_task_status(name: str, cancel_token=None) -> str | None:
    """The named task's Status column via schtasks /Query (CSV), or
    None when the query fails or its output can't be read. The CSV
    shape mirrors the list branch: name, next run, status."""
    rc, out, _err = _run(
        ["schtasks", "/Query", "/TN", name, "/FO", "CSV", "/NH"],
        timeout=60, cancel_token=cancel_token)
    if rc != 0 or not out.strip():
        return None
    try:
        for row in csv.reader(io.StringIO(out)):
            if len(row) >= 3 and row[0].strip().lower() == name.lower():
                return row[2].strip()
    except csv.Error:
        return None
    return None


def _parse_task_rows(out: str, include_microsoft: bool = False) -> list[tuple[str, str, str]]:
    """Parse `schtasks /Query /FO CSV /NH` output into
    (name, next-run, status) rows. Pure string work — no schtasks
    runs here. Built-in \\Microsoft\\ tasks are skipped unless
    include_microsoft is true; an unparseable answer yields []."""
    tasks: list[tuple[str, str, str]] = []
    try:
        for row in csv.reader(io.StringIO(out)):
            if len(row) < 3:
                continue
            tname = row[0].strip()
            if not tname:
                continue
            if not include_microsoft and tname.startswith("\\Microsoft\\"):
                continue
            tasks.append((tname, row[1].strip(), row[2].strip()))
    except csv.Error:
        return []
    return tasks


def _task_scheduler_control_mac(action: str, name: str,
                                include_microsoft: bool) -> str:
    """The macOS side of task_scheduler_control: user-domain
    launchd jobs. ``list`` shows label + status (launchctl does
    not publish a next-run time, and the result says so);
    ``run`` kickstarts the job; ``enable``/``disable`` toggle
    it, verified by re-reading its state. System daemons are
    refused — they live in the root domain."""
    if action == "list":
        jobs = launchctl_list()
        if jobs is None:
            return ("Couldn't list the scheduled jobs — launchctl "
                    "didn't answer.")
        if not jobs:
            return "No user scheduled jobs (launchd agents) found."
        cap = 30
        lines = [f"Scheduled jobs ({len(jobs)} launchd job(s) in "
                 "your user domain):"]
        for job in jobs[:cap]:
            state = "RUNNING" if job["running"] else "stopped"
            lines.append(f"• {job['label']} — status: {state}")
        if len(jobs) > cap:
            lines.append(f"…showing the first {cap} of {len(jobs)} jobs.")
        lines.append("(launchctl doesn't publish a next-run time, so "
                     "none is shown — the status is live.)")
        return "\n".join(lines)
    wanted = (name or "").strip()
    if not wanted:
        return (f"Tell me which job to {action}, e.g. name='com.example.job' — "
                "use action='list' to see the job labels.")
    state = launchctl_job_state(wanted)
    if state is None:
        return (f"No launchd job named '{wanted}' in your user domain. "
                "Use action='list' to see the exact labels — system "
                "daemons (the root domain) can't be changed from here.")
    if action == "run":
        if not launchctl_kickstart(wanted):
            return (f"Couldn't start the job '{wanted}' — launchctl "
                    "refused the kickstart.")
        seen = launchctl_job_state(wanted)
        if seen is not None and seen["running"]:
            return (f"Started scheduled job '{wanted}' (launchctl "
                    "confirms it is running).")
        return (f"Started scheduled job '{wanted}' — launchctl "
                "accepted the run request. (A job that finishes "
                "immediately shows as not running right after.)")
    if action in ("enable", "disable"):
        ok = (launchctl_enable(wanted) if action == "enable"
              else launchctl_disable(wanted))
        if not ok:
            return (f"Couldn't {action} the job '{wanted}' — launchctl "
                    "refused the change.")
        verb = "Enabled" if action == "enable" else "Disabled"
        # Verify: enable/disable flips the Disabled flag, which
        # launchctl list does not show directly — re-read the job
        # to confirm it still exists (a gone job is a failed
        # change, not a silent one).
        seen = launchctl_job_state(wanted)
        if seen is None:
            return (f"{verb} scheduled job '{wanted}' (launchctl "
                    "accepted the change; I couldn't read the job "
                    "back to confirm).")
        return (f"{verb} scheduled job '{wanted}' (confirmed — "
                "launchctl still lists the job).")
    return f"Unknown scheduled-task action: '{action}'."


def task_scheduler_control(action: str = "list", name: str = "",
                           include_microsoft: bool = False,
                           cancel_token=None,
                           confirm: bool = False) -> str:
    """List the user's scheduled tasks, or run/enable/disable one.
    include_microsoft (list only, default false) also shows the
    built-in \\Microsoft\\ tasks the list normally hides.
    B-14: run / enable / disable need confirm=true in-handler.
    B-18: cancel_token threads through every schtasks call, so a
    Stop ends a long query promptly.
    Mac: the same actions over user-domain launchd jobs —
    list (label + live status), run (kickstart), enable/disable
    (launchctl enable/disable), each verified by re-reading the
    job. launchctl publishes no next-run time."""
    act = (action or "list").strip().lower()
    if act not in ("list", "run", "enable", "disable"):
        return (f"Unknown scheduled-task action: '{action}'. "
                "Use one of: list, run, enable, disable.")
    if act != "list" and not confirm:
        return (f"Scheduled-task '{act}' needs the user's OK in VYUK's window - it "
                "runs or changes a task on this PC. Say yes to confirm it in VYUK's window.")
    if _is_macos():
        return _task_scheduler_control_mac(act, name, include_microsoft)
    if not _is_windows():
        return f"Scheduled tasks are a Windows feature — {_NOT_WINDOWS}"
    if act == "list":
        rc, out, err = _run(["schtasks", "/Query", "/FO", "CSV", "/NH"],
                            timeout=60, cancel_token=cancel_token)
        if rc != 0:
            return (f"Couldn't list scheduled tasks: "
                    f"{_tail(err or out) or 'schtasks failed.'}")
        tasks = _parse_task_rows(out, include_microsoft=bool(include_microsoft))
        if not tasks:
            if out.strip():
                return ("Couldn't read schtasks' answer — it came back in "
                        "a shape VYUK doesn't recognise.")
            if include_microsoft:
                return "No scheduled tasks found at all (Microsoft tasks included)."
            return ("No user scheduled tasks found "
                    "(built-in Microsoft tasks are not shown).")
        cap = 30
        shown = tasks[:cap]
        if include_microsoft:
            lines = [f"Scheduled tasks ({len(tasks)} task(s), "
                     "Microsoft tasks included):"]
        else:
            lines = [f"Scheduled tasks ({len(tasks)} user task(s), "
                     "Microsoft tasks hidden):"]
        for tname, nxt, status in shown:
            lines.append(f"• {tname} — next: {nxt or '—'}, status: {status or '—'}")
        if len(tasks) > cap:
            lines.append(f"…showing the first {cap} of {len(tasks)} tasks.")
        return "\n".join(lines)
    wanted = (name or "").strip()
    if not wanted:
        return (f"Tell me which task to {act}, e.g. name='\\MyTask' — "
                "use action='list' to see the task names.")
    if act == "run":
        args = ["schtasks", "/Run", "/TN", wanted]
        done = f"Started scheduled task '{wanted}' (schtasks confirmed the run request)."
    elif act == "enable":
        args = ["schtasks", "/Change", "/TN", wanted, "/ENABLE"]
        done = None
    else:
        args = ["schtasks", "/Change", "/TN", wanted, "/DISABLE"]
        done = None
    rc, out, err = _run(args, timeout=60, cancel_token=cancel_token)
    if rc == 0 and act in ("enable", "disable"):
        # Verify (audit m7): /Change's exit code is the request being
        # accepted — read the task's Status back and report what it
        # actually says now.
        status = _query_task_status(wanted, cancel_token=cancel_token)
        verb = "Enabled" if act == "enable" else "Disabled"
        if status is None:
            return (f"{verb} scheduled task '{wanted}' (schtasks "
                    "accepted the change; I couldn't read its status "
                    "back to confirm).")
        is_disabled = status.strip().lower() == "disabled"
        if (act == "disable") == is_disabled:
            return (f"{verb} scheduled task '{wanted}' "
                    f"(confirmed — its status now reads '{status}').")
        return (f"schtasks accepted the {act} for '{wanted}', but its "
                f"status still reads '{status}' — the change didn't "
                "take.")
    if rc == 0:
        return done
    detail = _tail(out or err) or "schtasks failed."
    if "access is denied" in detail.lower():
        detail += " (This usually needs an elevated/admin context.)"
    return f"Couldn't {act} scheduled task '{wanted}': {detail}"


# ---------------------------------------------------------------------------
# PRINTERS
# ---------------------------------------------------------------------------


# One printer-list query shared by list_printers and the
# set_default_printer read-back: each row is name + \x1f + '1' when
# that printer is the one flagged default.
_PRINTER_LIST_PS = (
    "$defs = @(Get-CimInstance Win32_Printer | "
    "Where-Object { $_.Default } | Select-Object -ExpandProperty Name); "
    "Get-Printer | ForEach-Object { $_.Name + [char]0x1f + "
    "$(if ($defs -contains $_.Name) { '1' } else { '0' }) }"
)


def _default_printer_name() -> str | None:
    """The name the printer list currently flags as default, or None
    when the list can't be read or nothing is flagged."""
    rc, rows, _err = _ps_structured(_PRINTER_LIST_PS, timeout=60)
    if rc != 0:
        return None
    for row in rows:
        if len(row) > 1 and row[1] == "1" and row[0]:
            return row[0]
    return None


def list_printers() -> str:
    """Every installed printer, with the default marked. Read-only.

    Mac: the same list from CUPS (``lpstat -p -d``) — printers
    are a system service on both platforms, only the query
    changes."""
    if _is_macos():
        result = lpstat_printers()
        if result is None:
            return "Couldn't list printers: lpstat didn't answer."
        printers, default = result
        if not printers:
            return "No printers installed on this Mac."
        lines = [f"Printers ({len(printers)}):"]
        for pname in printers:
            lines.append(f"• {pname}"
                         + (" (default)" if pname == default else ""))
        if default is None:
            lines.append("None of them is set as the default printer.")
        return "\n".join(lines)
    if not _is_windows():
        return f"Printer management here uses Windows printing — {_NOT_WINDOWS}"
    command = _PRINTER_LIST_PS
    rc, rows, err = _ps_structured(command, timeout=60)
    if rc != 0:
        return (f"Couldn't list printers: "
                f"{_tail(err) or 'the Windows print cmdlets failed.'}")
    printers = [(row[0], len(row) > 1 and row[1] == "1")
                for row in rows if row and row[0]]
    if not printers:
        return "No printers installed on this PC."
    lines = [f"Printers ({len(printers)}):"]
    for pname, is_default in printers:
        lines.append(f"• {pname}" + (" (default)" if is_default else ""))
    defaults = [p for p, is_default in printers if is_default]
    if not defaults:
        lines.append("None of them is set as the default printer.")
    elif len(defaults) > 1:
        lines.append("More than one printer is flagged as the "
                     "default (" + ", ".join(defaults) + ") — "
                     "Windows may pick either.")
    return "\n".join(lines)


# Phase 21 §1: printer STATE, not just the list. print_file verifies
# a job queued, but it cannot distinguish "printer off" from "job
# still spooling" — this query adds the Get-Printer status and the
# pending job count, so "print this" can say the printer is offline
# or out of paper BEFORE sending anything. Same _SEP shape as the
# list query, one extra pair of fields (status, job count).
_PRINTER_STATUS_PS = (
    "$defs = @(Get-CimInstance Win32_Printer | "
    "Where-Object { $_.Default } | Select-Object -ExpandProperty Name); "
    "Get-Printer | ForEach-Object { $_.Name + [char]0x1f + "
    "$(if ($defs -contains $_.Name) { '1' } else { '0' }) + [char]0x1f + "
    "$_.PrinterStatus + [char]0x1f + $_.JobCount }"
)

# Get-Printer statuses that mean "do not send a job and expect
# paper": anything but Normal is reported verbatim, and the ones
# below get a plain-language nudge in the result.
_PRINTER_BAD_STATUS = {
    "Offline": "the printer is offline",
    "PaperOut": "the printer is out of paper",
    "PaperJam": "there is a paper jam",
    "PaperProblem": "there is a paper problem",
    "ManualFeed": "the printer is waiting for paper to be fed by hand",
    "Error": "the printer reports an error",
    "NotAvailable": "the printer is not available",
    "NoToner": "the printer is out of toner",
    "DoorOpen": "a printer door is open",
    "OutOfMemory": "the printer is out of memory",
    "Paused": "the printer is paused, so jobs wait without printing",
    "UserIntervention": "the printer needs attention at the device",
    "OutputBinFull": "the printer output tray is full",
    "PendingDeletion": "the printer is being removed",
    "ServerUnknown": "the print server state is unknown",
}


def printer_bad_status(status) -> str | None:
    wanted = str(status or "").strip().lower()
    if not wanted:
        return None
    for name, plain in _PRINTER_BAD_STATUS.items():
        if name.lower() == wanted:
            return plain
    return None


def _parse_printer_status_rows(rows) -> list[dict]:
    """Rows from _PRINTER_STATUS_PS into [{name, default, status,
    jobs}] — pure, so the parse is testable without Windows. A row
    without a name is skipped; missing fields default to unknown."""
    out = []
    for row in rows or []:
        if not row or not str(row[0]).strip():
            continue
        jobs = 0
        try:
            jobs = int(str(row[3]).strip()) if len(row) > 3 else 0
        except (TypeError, ValueError):
            jobs = 0
        status = str(row[2]).strip() if len(row) > 2 else ""
        out.append({
            "name": str(row[0]).strip(),
            "default": len(row) > 1 and str(row[1]).strip() == "1",
            "status": status or "Unknown",
            "jobs": max(0, jobs),
        })
    return out


def get_printers() -> list[dict] | None:
    """Structured printer list [{name, default, status, jobs}], or
    None when the list cannot be read (non-Windows, or the Windows
    print cmdlets failed). Read-only — the one read both
    printer_status and print_this use, so the ambiguity check and
    the status report can never disagree."""
    if not _is_windows():
        return None
    rc, rows, err = _ps_structured(_PRINTER_STATUS_PS, timeout=60)
    if rc != 0:
        return None
    return _parse_printer_status_rows(rows)


def printer_status() -> str:
    """Printer state, read-only: each printer with its status and
    pending job count, the default marked. A printer that is off,
    out of paper or jammed is named plainly — queue-verified is
    not paper-out (plan L-21-2), and this is the check that says
    so before a job is sent."""
    printers = get_printers()
    if printers is None:
        if not _is_windows():
            return f"Printer status uses Windows printing — {_NOT_WINDOWS}"
        return ("Couldn't read printer status: the Windows print "
                "cmdlets failed.")
    if not printers:
        return "No printers installed on this PC."
    lines = [f"Printers ({len(printers)}):"]
    for printer in printers:
        status = printer["status"] or "Unknown"
        line = (f"• {printer['name']}"
                + (" (default)" if printer["default"] else "")
                + f" — {status}, {printer['jobs']} job"
                + ("s" if printer["jobs"] != 1 else "")
                + " waiting")
        nudge = printer_bad_status(status)
        if nudge:
            line += f" ({nudge} — check it before printing)"
        lines.append(line)
    defaults = [p["name"] for p in printers if p["default"]]
    if not defaults:
        lines.append("None of them is set as the default printer.")
    elif len(defaults) > 1:
        lines.append("More than one printer is flagged as the "
                     "default (" + ", ".join(defaults) + ") — "
                     "Windows may pick either.")
    return "\n".join(lines)


def set_default_printer(name: str) -> str:
    """Make an installed printer the default via winspool.drv.

    Mac: the same change via ``lpoptions -d``, verified by
    reading the default back from ``lpstat -d``."""
    wanted = (name or "").strip()
    if not wanted:
        return ("Tell me which printer should become the default — "
                "use list_printers to see the installed names.")
    if _is_macos():
        result = lpstat_printers()
        if result is None:
            return "Couldn't change the default printer: lpstat didn't answer."
        printers, _default = result
        if wanted not in printers:
            return (f"No printer named '{wanted}' is installed — use "
                    "list_printers to see the installed names.")
        if not lpoptions_default(wanted):
            return (f"Couldn't set '{wanted}' as the default printer — "
                    "lpoptions refused the change.")
        result = lpstat_printers()
        actual = result[1] if result is not None else None
        if actual is not None and actual.lower() == wanted.lower():
            return (f"Default printer is now '{wanted}' "
                    "(confirmed — it comes back flagged as the "
                    "default in the printer list).")
        if actual is not None:
            return (f"macOS accepted '{wanted}' as the default "
                    f"printer, but the printer list still flags "
                    f"'{actual}' as the default — the change "
                    "didn't take.")
        return (f"Default printer set to '{wanted}' — macOS "
                "accepted the change, but I couldn't read the "
                "printer list back to confirm it took.")
    if not _is_windows():
        return f"Default-printer changes are a Windows feature — {_NOT_WINDOWS}"
    try:
        import ctypes

        spool = ctypes.WinDLL("winspool.drv", use_last_error=True)
        spool.SetDefaultPrinterW.argtypes = [ctypes.c_wchar_p]
        spool.SetDefaultPrinterW.restype = ctypes.c_bool
        ok = spool.SetDefaultPrinterW(wanted)
        if ok:
            # Verify (audit m5): the API's word alone isn't the
            # house standard — read the printer list back and report
            # the name it actually flags as default.
            actual = _default_printer_name()
            if actual is not None and actual.lower() == wanted.lower():
                return (f"Default printer is now '{wanted}' "
                        "(confirmed — it comes back flagged as the "
                        "default in the printer list).")
            if actual is not None:
                return (f"Windows accepted '{wanted}' as the default "
                        f"printer, but the printer list still flags "
                        f"'{actual}' as the default — the change "
                        "didn't take. Windows' 'let Windows manage "
                        "my default printer' setting can do this.")
            return (f"Default printer set to '{wanted}' — Windows "
                    "accepted the change, but I couldn't read the "
                    "printer list back to confirm it took.")
        code = ctypes.get_last_error()
        return (f"Windows refused to set '{wanted}' as the default printer "
                f"(error {code}). Check the name matches an installed "
                "printer exactly — use list_printers to see them.")
    except Exception as e:  # noqa: BLE001
        return f"Couldn't change the default printer: {e}"


# ---------------------------------------------------------------------------
# VPN — saved rasdial connections
# ---------------------------------------------------------------------------


def _vpn_status(cancel_token=None) -> str:
    """What rasdial reports right now: 'No VPN connection is
    active right now.', 'VPN connected: <names>.' or an honest
    'couldn't read' line. The status branch of vpn_control and
    the connect/disconnect verification both read through here,
    so a connect/disconnect is never claimed on rasdial's exit
    code alone (B-10)."""
    rc, out, err = _run(["rasdial"], timeout=30,
                        cancel_token=cancel_token)
    text = out or err
    if "no connections" in text.lower():
        return "No VPN connection is active right now."
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if "connected to" in text.lower():
        names = []
        seen_marker = False
        for ln in lines:
            if ln.lower().startswith("connected to"):
                seen_marker = True
                continue
            if seen_marker:
                if ln.lower().startswith("command completed"):
                    break
                names.append(ln)
        if names:
            return f"VPN connected: {', '.join(names)}."
    preview = "\n".join(lines[:5]) if lines else "no output"
    return ("Couldn't confidently read the VPN status from rasdial. "
            f"It said:\n{preview}")


def vpn_control(action: str = "status", name: str = "",
                cancel_token=None, confirm: bool = False) -> str:
    """Status / connect / disconnect for saved Windows VPN connections.
    B-14: connect / disconnect need confirm=true in-handler —
    they reroute the machine's traffic. B-18: cancel_token
    threads through every rasdial call (connect allows 90 s).
    Mac: the same actions over the VPN services in System Settings
    (``scutil --nc list/start/stop``). Only services with saved
    credentials can connect — scutil can't prompt here either."""
    act = (action or "status").strip().lower()
    if act not in ("status", "connect", "disconnect"):
        return (f"Unknown VPN action: '{action}'. "
                "Use one of: status, connect, disconnect.")
    if act != "status" and not confirm:
        return (f"VPN '{act}' needs the user's OK in VYUK's window - it changes how "
                "this PC's traffic is routed. Say yes to confirm it in VYUK's window.")
    if _is_macos():
        return _vpn_control_mac(act, name)
    if not _is_windows():
        return f"rasdial VPN connections are a Windows feature — {_NOT_WINDOWS}"
    if act == "status":
        return _vpn_status(cancel_token=cancel_token)
    if act == "disconnect":
        rc, out, err = _run(["rasdial", "/disconnect"], timeout=30,
                            cancel_token=cancel_token)
        text = out or err
        if "no connections" in text.lower():
            return "No VPN was connected, so nothing was disconnected."
        if rc == 0:
            # B-10: rasdial's exit code is the request being
            # accepted — re-read the status and report what it
            # actually shows now.
            after = _vpn_status(cancel_token=cancel_token)
            if after == "No VPN connection is active right now.":
                return ("VPN disconnected (confirmed — rasdial now "
                        "reports no active connection).")
            if after.startswith("VPN connected:"):
                return (f"rasdial reported the disconnect, but the "
                        f"status still shows {after} — the "
                        "disconnect didn't take.")
            return (f"rasdial reported the disconnect, but I "
                    f"couldn't read the VPN status back to confirm "
                    f"it took: {after}")
        return f"Couldn't disconnect the VPN: {_tail(text) or 'rasdial failed.'}"
    wanted = (name or "").strip()
    if not wanted:
        return ("Tell me which saved VPN connection to dial, "
                "e.g. name='Office VPN'. Only connections with saved "
                "credentials can connect — rasdial can't prompt here.")
    if wanted.startswith(("/", "-")):
        return (f"'{name}' doesn't look like a saved VPN connection "
                "name (it can't start with '/' or '-').")
    rc, out, err = _run(["rasdial", wanted], timeout=90,
                        cancel_token=cancel_token)
    text = out or err
    if rc == 0:
        # B-10: re-read the status — the exit code alone never
        # proves the tunnel is up.
        after = _vpn_status(cancel_token=cancel_token)
        if after.startswith("VPN connected:") \
                and wanted.lower() in after.lower():
            return (f"Connected to VPN '{wanted}' — confirmed: "
                    f"{after}")
        if after == "No VPN connection is active right now.":
            return (f"rasdial completed for '{wanted}', but no VPN "
                    "connection is active now — the connection "
                    "didn't take.")
        if after.startswith("VPN connected:"):
            return (f"rasdial completed for '{wanted}', but the "
                    f"status shows {after} — a different connection "
                    "than the one asked for, so check before "
                    "trusting it.")
        return (f"rasdial completed for '{wanted}', but I couldn't "
                f"read the VPN status back to confirm it took: "
                f"{after}")
    return (f"Couldn't connect to VPN '{wanted}': "
            f"{_tail(text) or 'rasdial failed.'}")


# ---------------------------------------------------------------------------
# DISPLAY — screen-off timeout via powercfg
# ---------------------------------------------------------------------------


def _vpn_control_mac(act: str, name: str) -> str:
    """The macOS side of vpn_control (see its docstring)."""
    if act == "status":
        services = scutil_nc_list()
        if services is None:
            return "Couldn't read the VPN status — scutil didn't answer."
        if not services:
            return "No VPN services are configured on this Mac."
        connected = [s for s in services if s["status"] == "Connected"]
        if connected:
            names = ", ".join(s["name"] for s in connected)
            return f"VPN connected: {names}."
        lines = ["No VPN connection is active right now. Configured services:"]
        for svc in services:
            lines.append(f"• {svc['name']} — {svc['status']}")
        return "\n".join(lines)
    wanted = (name or "").strip()
    if not wanted:
        return ("Tell me which saved VPN service to connect or disconnect, "
                "e.g. name='Office VPN'. Only services with saved "
                "credentials can connect — scutil can't prompt here.")
    services = scutil_nc_list()
    if services is None:
        return "Couldn't read the VPN services — scutil didn't answer."
    match = next((s for s in services
                  if s["name"].lower() == wanted.lower()
                  or wanted.lower() in s["name"].lower()), None)
    if match is None:
        names = ", ".join(s["name"] for s in services) if services else "none configured"
        return (f"No VPN service named '{wanted}' — configured services: "
                f"{names}.")
    target = match["name"]
    if act == "disconnect":
        ok, detail = scutil_nc_stop(target)
        if ok:
            return f"VPN disconnected ('{target}' — scutil confirmed)."
        return f"Couldn't disconnect the VPN '{target}': {detail or 'scutil failed.'}"
    ok, detail = scutil_nc_start(target)
    if ok:
        return (f"Connected to VPN '{target}' — scutil completed the "
                "connection.")
    return (f"Couldn't connect to VPN '{target}': "
            f"{detail or 'scutil failed.'}")


def _set_screen_timeout_mac(mins: int, scope: str) -> str:
    """The macOS side of set_screen_timeout (see its docstring)."""
    targets = []
    if scope in ("battery", "both"):
        targets.append(("on battery", "b", "battery"))
    if scope in ("plugged", "both"):
        targets.append(("when plugged in", "c", "ac"))
    failures = []
    done_labels = []
    for label, flag, _profile in targets:
        ok, detail = pmset_set(flag, "displaysleep", str(mins))
        if ok:
            done_labels.append(label)
        else:
            failures.append(f"{label}: {detail}")
    amount = "never turn off" if mins == 0 else f"turn off after {mins} minute(s)"
    if failures and not done_labels:
        return ("Couldn't set the screen timeout — "
                + "; ".join(failures)
                + " (Changing pmset settings needs administrator "
                  "privileges — run VYUK as an administrator, or "
                  "change it in System Settings → Lock Screen.)")
    if failures:
        return (f"Screen set to {amount} {' and '.join(done_labels)}, but "
                "one change failed — " + "; ".join(failures))
    # Verify: read the stored per-source values back.
    custom = pmset_custom()
    if custom is None:
        return (f"Screen timeout set: {amount} ({' and '.join(done_labels)}). "
                "pmset accepted the change (I couldn't read the values "
                "back to confirm).")
    per_scope = {"on battery": "battery", "when plugged in": "ac"}
    mismatched = []
    for label in done_labels:
        profile = per_scope[label]
        raw = custom.get(profile, {}).get("displaysleep")
        try:
            seen = int(raw) if raw is not None else None
        except ValueError:
            seen = None
        if seen != mins:
            mismatched.append(
                f"{label} now reads "
                f"{_timeout_phrase(seen * 60) if seen is not None else 'unreadable'}")
    if mismatched:
        return (f"Screen timeout: pmset accepted the change, but the "
                "read-back doesn't match — " + "; ".join(mismatched)
                + ". The change may not have taken.")
    return (f"Screen timeout set and confirmed: {amount} "
            f"({' and '.join(done_labels)}) — read back from pmset.")


def _read_video_idle_seconds(cancel_token=None) -> tuple[int, int] | None:
    """(ac_seconds, dc_seconds) for the display-off setting, read
    back with powercfg /query, or None when it can't be read.

    The query is scoped to the single VIDEOIDLE setting; its output
    lists several '…: 0x…' values (min, max, increment, then the two
    current indexes), so the AC and DC indexes are taken as the LAST
    two hex values — position, never a localised label."""
    import re

    rc, out, _err = _run(
        ["powercfg", "/query", "SCHEME_CURRENT", "SUB_VIDEO", "VIDEOIDLE"],
        timeout=30, cancel_token=cancel_token)
    if rc != 0:
        return None
    values = re.findall(r":\s*0x([0-9a-fA-F]+)", out or "")
    if len(values) < 2:
        return None
    try:
        return int(values[-2], 16), int(values[-1], 16)
    except ValueError:
        return None


def _timeout_phrase(seconds: int) -> str:
    """A stored timeout in seconds as the words the receipts use."""
    if seconds == 0:
        return "never turn off"
    if seconds % 60 == 0:
        return f"turn off after {seconds // 60} minute(s)"
    return f"turn off after {seconds} second(s)"


def set_screen_timeout(minutes: int, on: str = "both",
                       cancel_token=None) -> str:
    """Set how long the display stays on before turning off.
    B-18: cancel_token threads through the powercfg calls, so a
    Stop ends the change promptly. (Deliberate exemption: this
    tool has no in-handler confirm check — see the v5.9 note in
    tool_classification.py.)
    Mac: the same setting via ``pmset displaysleep`` (per power
    source: battery / AC / both), verified by reading the stored
    values back with ``pmset -g custom``. Changing pmset settings
    needs administrator privileges — a non-admin VYUK gets that
    refusal from pmset itself, reported honestly."""
    try:
        mins = int(minutes)
    except (TypeError, ValueError):
        return (f"Screen timeout needs a whole number of minutes, "
                f"got '{minutes}'.")
    if mins < 0 or mins > 600:
        return ("Screen timeout must be between 0 and 600 minutes "
                f"(0 = never turn the screen off); got {mins}.")
    scope = (on or "both").strip().lower()
    if scope not in ("battery", "plugged", "both"):
        return (f"Unknown scope: '{on}'. "
                "Use 'battery', 'plugged' or 'both'.")
    if _is_macos():
        return _set_screen_timeout_mac(mins, scope)
    if not _is_windows():
        return f"Screen timeout via powercfg is a Windows feature — {_NOT_WINDOWS}"
    targets = []
    if scope in ("battery", "both"):
        targets.append(("on battery", "monitor-timeout-dc"))
    if scope in ("plugged", "both"):
        targets.append(("when plugged in", "monitor-timeout-ac"))
    failures = []
    done_labels = []
    for label, setting in targets:
        rc, out, err = _run(["powercfg", "/change", setting, str(mins)],
                            timeout=30, cancel_token=cancel_token)
        if rc == 0:
            done_labels.append(label)
        else:
            failures.append(f"{label}: {_tail(err or out) or 'powercfg failed.'}")
    amount = "never turn off" if mins == 0 else f"turn off after {mins} minute(s)"
    if failures and not done_labels:
        return ("Couldn't set the screen timeout — "
                + "; ".join(failures))
    if failures:
        return (f"Screen set to {amount} {' and '.join(done_labels)}, but "
                "one change failed — " + "; ".join(failures))
    # Verify (audit m6): read the stored VIDEOIDLE values back and
    # report what Windows actually holds now, per scope changed.
    readback = _read_video_idle_seconds(cancel_token=cancel_token)
    if readback is None:
        return (f"Screen timeout set: {amount} ({' and '.join(done_labels)}). "
                "powercfg accepted the change (I couldn't read the value "
                "back to confirm).")
    ac_secs, dc_secs = readback
    wanted_secs = mins * 60
    per_scope = {"on battery": dc_secs, "when plugged in": ac_secs}
    mismatched = [
        f"{label} now reads {_timeout_phrase(per_scope[label])}"
        for label in done_labels if per_scope[label] != wanted_secs
    ]
    if mismatched:
        return (f"Screen timeout: powercfg accepted the change, but the "
                "read-back doesn't match — " + "; ".join(mismatched)
                + ". The change may not have taken.")
    return (f"Screen timeout set and confirmed: {amount} "
            f"({' and '.join(done_labels)}) — read back from Windows.")
