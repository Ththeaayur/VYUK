"""Part of the skills_system_inventory split (Phase A batch A28): see
skills_system_inventory.py (facade) for the pack docstring and registration.
Move only — bodies verbatim from the original module.
"""

# INTENTIONAL: cross-part names — security functions resolve these bare
# names in their defining module's globals, so they are imported here,
# not relied on from the facade (bare-name rule, plan §2 P3).
from .skills_system3_helpers import (
    _NOT_WINDOWS,
    _bool_word,
    _field,
    _is_windows,
    _looks_admin_denied,
    _ps_structured,
    _run,
    _tail,
)
# Mac Phase 6 Group D: the darwin branches route through the shared
# Mac seam (core/skills_mac.py) — spctl (Gatekeeper), fdesetup
# (FileVault), socketfilterfw (firewall), csrutil (SIP). There is
# no Microsoft Defender on macOS; XProtect has no user-facing
# status command, and the result says so.
from .skills_mac import (
    _is_macos,
    _mac_refusal,
    csrutil_status,
    fdesetup_status,
    firewall_state,
    spctl_status,
)


# ---------------------------------------------------------------------------
# SECURITY — Defender + firewall posture (read-only)
# ---------------------------------------------------------------------------


def _security_status_mac() -> str:
    """The macOS side of security_status."""
    lines = ["Security status:"]
    partial: list[str] = []
    gatekeeper = spctl_status()
    if gatekeeper is None:
        partial.append("Gatekeeper")
        lines.append("• Gatekeeper: couldn't be read.")
    else:
        lines.append(f"• Gatekeeper (app notarisation checks): {gatekeeper}.")
    vault = fdesetup_status()
    if vault is None:
        partial.append("FileVault")
        lines.append("• FileVault (disk encryption): couldn't be read.")
    else:
        lines.append(f"• FileVault (disk encryption): {vault}.")
    fw = firewall_state()
    if fw is None:
        partial.append("firewall")
        lines.append("• Firewall: couldn't be read.")
    else:
        lines.append(f"• Firewall: {'on' if fw else 'off'}.")
    sip = csrutil_status()
    if sip is None:
        partial.append("System Integrity Protection")
        lines.append("• System Integrity Protection: couldn't be read.")
    else:
        lines.append(f"• {sip}")
    lines.append("• Antivirus: no Microsoft Defender on macOS — XProtect "
                 "is built in and has no user-facing status command, so "
                 "no antivirus state is claimed here.")
    if partial:
        lines.append(f"(Partial picture: {', '.join(partial)} "
                     "unavailable — the rest is as shown.)")
    return "\n".join(lines)


def _format_security(rc: int, rows: list[list[str]], err: str) -> str:
    """Format Defender + firewall rows. Pure — tested directly.
    Missing pieces are reported as missing, never guessed."""
    defender: list[str] | None = None
    firewall: list[tuple[str, str]] = []
    for row in rows:
        tag = _field(row, 0)
        if tag == "DEF":
            defender = row
        elif tag == "FW":
            firewall.append((_field(row, 1), _field(row, 2)))
    if defender is None and not firewall:
        if rc != 0:
            return (f"Couldn't read the security status: "
                    f"{_tail(err) or 'the security cmdlets failed.'}")
        return ("Couldn't read the security status — neither the "
                "Defender cmdlets nor the firewall cmdlets answered.")
    lines = ["Security status:"]
    partial: list[str] = []
    if defender is None:
        partial.append("antivirus")
        lines.append("• Antivirus (Defender): couldn't be read.")
    elif _field(defender, 1).lower() == "unavailable":
        partial.append("antivirus")
        lines.append("• Antivirus: the Defender cmdlets aren't "
                     "available, so VYUK can't see the antivirus "
                     "state — a third-party antivirus may be "
                     "managing protection instead.")
    else:
        lines.append(f"• Antivirus (Defender): "
                     f"{_bool_word(_field(defender, 1))}")
        lines.append(f"• Real-time protection: "
                     f"{_bool_word(_field(defender, 2))}")
        sig = _field(defender, 3)
        lines.append(f"• Signatures last updated: {sig or 'unknown'}")
        scan = _field(defender, 4)
        lines.append(f"• Last quick scan ended: {scan or 'unknown'}")
    if firewall:
        states = ", ".join(f"{name} {_bool_word(enabled)}"
                           for name, enabled in firewall)
        lines.append(f"• Firewall profiles: {states}")
    else:
        partial.append("firewall")
        lines.append("• Firewall: couldn't be read.")
    if partial:
        lines.append(f"(Partial picture: {', '.join(partial)} "
                     "unavailable — the rest is as shown.)")
    return "\n".join(lines)


def security_status() -> str:
    """Defender state + firewall profile states. Read-only.

    Mac: Gatekeeper (spctl), FileVault (fdesetup), the application
    firewall (socketfilterfw) and SIP (csrutil). There is no
    Microsoft Defender on macOS — XProtect is built in and has no
    user-facing status command, so no antivirus line is claimed."""
    if _is_macos():
        return _security_status_mac()
    if not _is_windows():
        return f"Windows security status has no meaning here — {_NOT_WINDOWS}"
    sep = "[char]0x1f"
    command = (
        "try { $s = Get-MpComputerStatus -ErrorAction Stop; "
        f"'DEF' + {sep} + $s.AntivirusEnabled + {sep} + "
        f"$s.RealTimeProtectionEnabled + {sep} + "
        "$(if ($s.AntivirusSignatureLastUpdated) { "
        "$s.AntivirusSignatureLastUpdated.ToString('yyyy-MM-dd HH:mm') } "
        f"else {{ '' }}) + {sep} + "
        "$(if ($s.QuickScanEndTime) { "
        "$s.QuickScanEndTime.ToString('yyyy-MM-dd HH:mm') } "
        "else { '' }) } "
        f"catch {{ 'DEF' + {sep} + 'unavailable' }}; "
        "try { Get-NetFirewallProfile | ForEach-Object { "
        f"'FW' + {sep} + $_.Name + {sep} + $_.Enabled }} }} "
        "catch { }"
    )
    rc, rows, err = _ps_structured(command, timeout=60)
    return _format_security(rc, rows, err)


# ---------------------------------------------------------------------------
# FIREWALL — profile states + on/off (state changes re-read to verify)
# ---------------------------------------------------------------------------

_FIREWALL_PS_READ = (
    "Get-NetFirewallProfile | ForEach-Object { "
    "$_.Name + [char]0x1f + $_.Enabled }"
)


def _format_firewall(rows: list[list[str]]) -> str:
    profiles = [(_field(r, 0), _field(r, 1)) for r in rows if _field(r, 0)]
    if not profiles:
        return ""
    states = ", ".join(f"{name} {_bool_word(enabled)}"
                       for name, enabled in profiles)
    return states


def firewall_control(action: str = "status",
                     confirm: bool = False) -> str:
    """Read or set the Windows firewall across all profiles.
    B-14: changing the firewall needs confirm=true in-handler —
    'disable' turns off every profile at once — so a direct
    handler call, routine, or future gate change cannot run it
    unchecked. Status stays free.
    Mac: status reads the application firewall via
    ``socketfilterfw --getglobalstate``. Enabling/disabling needs
    administrator privileges (``sudo socketfilterfw
    --setglobalstate``), which VYUK does not escalate to — those
    actions refuse with that reason."""
    act = action.strip().lower() if isinstance(action, str) else ""
    if not act and (action is None or isinstance(action, str)):
        act = "status"
    if act not in ("status", "enable", "disable"):
        return (f"Unknown firewall action: '{action}'. "
                "Use one of: status, enable, disable.")
    if act != "status" and confirm is not True:
        return (f"Changing the firewall ({act} on all profiles) "
                "needs the user's OK in VYUK's window - disabling it leaves the PC "
                "unprotected. Say yes to confirm it in VYUK's window.")
    if _is_macos():
        if act == "status":
            state = firewall_state()
            if state is None:
                return ("Couldn't read the firewall state — "
                        "socketfilterfw didn't answer.")
            return f"Firewall: {'on' if state else 'off'}."
        return _mac_refusal(
            f"Turning the firewall {act}d",
            "it needs administrator privileges (sudo "
            "/usr/libexec/ApplicationFirewall/socketfilterfw "
            "--setglobalstate on/off), and VYUK does not escalate "
            "to administrator. Change it in System Settings → "
            "Network → Firewall, or with sudo in Terminal.")
    if not _is_windows():
        return f"The Windows firewall only exists on Windows — {_NOT_WINDOWS}"
    if act == "status":
        rc, rows, err = _ps_structured(_FIREWALL_PS_READ, timeout=60)
        states = _format_firewall(rows)
        if not states:
            return (f"Couldn't read the firewall state: "
                    f"{_tail(err) or 'Get-NetFirewallProfile failed.'}")
        return f"Firewall profiles: {states}."
    _rc0, prior_rows, _err0 = _ps_structured(_FIREWALL_PS_READ,
                                             timeout=60)
    prior = [(_field(r, 0), _bool_word(
        r[1] if len(r) > 1 else "")) for r in prior_rows
        if _field(r, 0)]
    want = "true" if act == "enable" else "false"
    rc, out, err = _run(
        ["powershell", "-NoProfile", "-Command",
         f"Set-NetFirewallProfile -All -Enabled ${want}"],
        timeout=60)
    if rc != 0:
        detail = _tail(err or out) or "Set-NetFirewallProfile failed."
        if _looks_admin_denied(detail):
            return ("Couldn't change the firewall — that needs an "
                    "administrator context, which VYUK isn't running "
                    f"in. Windows said: {detail}")
        return f"Couldn't change the firewall: {detail}"
    # The set command claims nothing by itself — re-read the truth.
    rc2, rows, err2 = _ps_structured(_FIREWALL_PS_READ, timeout=60)
    states = _format_firewall(rows)
    verb = "enabled" if act == "enable" else "disabled"
    if not states:
        return (f"The firewall {verb} command was accepted, but VYUK "
                "couldn't re-read the profile states to confirm "
                f"({_tail(err2) or 'the read-back failed'}).")
    expected = "on" if act == "enable" else "off"
    if all(_bool_word(en) == expected for _n, en in
           [(r[0], r[1] if len(r) > 1 else "") for r in rows if _field(r, 0)]):
        return f"Firewall {verb} on all profiles — confirmed: {states}."
    revert_note = ""
    if prior:
        restored = True
        for name, was in prior:
            if was not in ("on", "off"):
                restored = False
                continue
            rc_back, _o, _e = _run(
                ["powershell", "-NoProfile", "-Command",
                 "Set-NetFirewallProfile -Name "
                 f"'{name.replace(chr(39), chr(39) * 2)}' "
                 f"-Enabled ${'true' if was == 'on' else 'false'}"],
                timeout=60)
            if rc_back != 0:
                restored = False
        revert_note = (
            " VYUK put every profile back to how it was before."
            if restored else
            " VYUK tried to put the profiles back to how they "
            "were before, but that did not fully work either.")
    return (f"The firewall {verb} command ran, but the profiles now "
            f"read: {states} — not uniformly {expected}, so check "
            f"before trusting it.{revert_note}")
