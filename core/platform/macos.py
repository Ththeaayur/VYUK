"""
MacBackend — the EXPERIMENTAL macOS platform backend
(v5.50, programme item 42).

EXPERIMENTAL: this backend is contract-tested only against
faked OS seams (see core/platform/_seamed.py for the seam
protocol). It has NOT been run against a real Mac. What is
proven: the full PlatformBackend surface, import-safety on
every OS, and honest fail-soft behaviour when no seam and no
real macOS API answers. What is NOT proven is listed in the
phase-5 notes (PORTING.md's macOS section is the spec it was
written against):

  * Input — no hook is wired: there is no input engine on
    this platform, so input is honestly unavailable. The
    Accessibility permission gate (AXIsProcessTrusted) cannot
    be probed without the real API, so an untrusted process's
    dropped input is UNPROVEN territory — nothing here claims
    delivery it cannot verify.
  * Windows — NSWorkspace / AXUIElement window lists: no real
    hook is wired (no seam → the honest unavailable sentence).
  * Accessibility — the AXUIElement tree: no real hook wired.
    The IsPassword equivalent IS specified: a secure text field
    has role AXSecureTextField (→ True); a readable non-secure
    element is False; an unreadable role is None (UNKNOWN,
    never False) — _password_verdict implements exactly that
    for element dicts / role-carrying objects.
  * Screenshot — REFUSED in Mac Phase 2 (was: the real-OS hook
    tried PIL ImageGrab): a denied Screen Recording grant yields
    a wallpaper-only image on modern macOS, and denial detection
    (CGPreflightScreenCaptureAccess) is NOT wired until Phase 3
    — so a PIL grab could ship a desktop-background "capture"
    as if it were the screen. Until Phase 3 wires the
    ScreenCaptureKit grab + denial detection, _os_grab returns
    (False, None) and capture_screen raises the honest
    unavailable sentence. No wallpaper frame ever ships.

All OS-specific imports are lazy and guarded: this module
imports cleanly on Linux and Windows.
"""

from __future__ import annotations

from ._seamed import SeamedBackend


class MacBackend(SeamedBackend):
    """macOS backend (EXPERIMENTAL — see module docstring)."""

    name = "darwin"

    _a11y_unavailable = (
        "Accessibility (the macOS Accessibility API) isn't available "
        "on this system yet — no AXUIElement seam could be reached, "
        "so no controls were read.")
    _input_unavailable = (
        "Input isn't available on this macOS system yet — no input "
        "seam could run (no native input engine is wired, or the "
        "Accessibility permission is not granted), so nothing was sent.")
    _windows_unavailable = (
        "Window control isn't available on this macOS system yet — "
        "no NSWorkspace/Accessibility window seam could be reached, "
        "so no windows were touched.")

    def __init__(self, requested_platform: str = "darwin",
                 seams: dict | None = None) -> None:
        super().__init__(requested_platform=requested_platform or "darwin",
                         seams=seams)

    # -- password verdict: AXSecureTextField role --------------------

    def _password_verdict(self, el):
        role = None
        if isinstance(el, dict):
            role = el.get("role") or el.get("control_type")
            verdict = el.get("is_password")
            if isinstance(verdict, bool):
                return verdict
        else:
            role = getattr(el, "role", None) or getattr(
                el, "control_type", None)
        if role is None:
            return None  # role unreadable → UNKNOWN, never False
        if str(role) == "AXSecureTextField":
            return True
        return False

    def is_password_control(self, el):
        if el is None:
            return None
        if isinstance(el, dict) and "role" not in el \
                and "is_password" not in el:
            # A plain seam element dict without macOS role data:
            # the shared dict rule applies (bool or UNKNOWN).
            verdict = el.get("is_password")
            return verdict if isinstance(verdict, bool) else None
        return self._password_verdict(el)

    # -- real-OS hooks (lazy, guarded; unproven on real hardware) ---

    def _os_input(self, method: str, *args, **kw):
        """No native input engine is wired on this platform: the
        input hooks were driven by a third-party input library
        this build no longer ships. (False, None) throughout —
        the caller phrases the honest unavailable sentence, and
        nothing here ever claims delivery it cannot perform."""
        return False, None

    def _os_grab(self, full_screen: bool = False):
        """Mac Phase 2: capture REFUSES until Phase 3 wires the
        real grab. A PIL ImageGrab here would run on a real Mac
        — but with Screen Recording denied it returns the
        wallpaper, and denial detection is not wired yet, so the
        grab could silently ship a background as the screen.
        (False, None) throughout — capture_screen raises the
        honest unavailable sentence, and take_screenshot phrases
        it. Phase 3 replaces this with the ScreenCaptureKit grab
        + CGPreflightScreenCaptureAccess denial detection."""
        return False, None
