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

  * Input — WIRED in Mac Phase 3d
    (``core/platform/_macos_native.py``): Quartz ``CGEvent``
    type (Unicode-string path, one down/up pair per character),
    hotkey (named-key → ``CGKeyCode`` table, US ANSI layout for
    a–z/0–9/punctuation, Unicode path where no keycode is known;
    every pressed key released in a ``finally``; unknown keys
    refused by name), mouse move (stepped glide with the
    human-takeover abort), click (glide-then-click, double-click
    = two down/up pairs), scroll (vertical vs horizontal wheel),
    drag (button held across stepped moves, released in a
    ``finally``), and cursor position — all in true pixels via
    the 3a Retina geometry. The Accessibility trust gate
    (``AXIsProcessTrusted``) refuses undeliverable with the exact
    Settings path when untrusted, and fails closed with an
    "unproven" sentence when the probe itself is unavailable;
    the ``set_value`` focus-and-type fallback (focus + Cmd+A +
    type) is wired in the same provider. Still UNVERIFIED on a
    real Mac (D-MAC-6): no Mac exists, so every live call is
    proven here only against faked frameworks.
  * Windows — WIRED in Mac Phase 3b
    (``core/platform/_macos_native.py``): NSWorkspace +
    AXUIElement list/foreground/focus/minimise/maximise/close/
    terminate, with the CG window number as the hwnd. Listing
    needs no TCC grant; the acting methods refuse undeliverable
    with the exact Settings path when AXIsProcessTrusted is
    False. macOS has no true maximise — maximise sizes the
    window to the display and the receipt says so. Still
    UNVERIFIED on a real Mac (D-MAC-6): no Mac exists, so every
    live call is proven here only against faked frameworks.
  * Accessibility — WIRED in Mac Phase 3c
    (``core/platform/_macos_native.py``): AXUIElement tree / find /
    click / set_value / focused / element_at, with the
    ``kAXChildrenAttribute`` walk (depth ≤ 8, nodes ≤ 300),
    Windows-style role mapping, Retina pixel rects, and the hard
    password rule (AXSecureTextField → True, readable non-secure
    → False, unreadable role → None). Click re-resolves a dead
    element by (role, name, rect) and never clicks stale
    coordinates; set_value is value-attribute only — the
    focus-and-type fallback is 3d's. All six methods refuse when
    Accessibility is untrusted, and the refusal names the exact
    Settings path. Still UNVERIFIED on a real Mac (D-MAC-6): no
    Mac exists, so every live call is proven here only against
    faked frameworks.
  * Screenshot — WIRED in Mac Phase 3a
    (``core/platform/_macos_native.py``): the grab is
    ``CGWindowListCreateImage`` via pyobjc Quartz, with the
    no-prompt denial probe ``CGPreflightScreenCaptureAccess``
    checked FIRST — a denied Screen Recording grant raises with
    the exact Settings path instead of shipping a wallpaper-only
    frame, and a foreground crop is a real single-window capture
    (``CGWindowListCopyWindowInfo`` frontmost rect +
    ``kCGWindowListOptionIncludingWindow``). Retina geometry is
    converted points→pixels so the true-pixels contract holds.
    Still UNVERIFIED on a real Mac (D-MAC-6): no Mac exists, so
    every live call is proven here only against faked frameworks.

All OS-specific imports are lazy and guarded: this module
imports cleanly on Linux and Windows.
"""

from __future__ import annotations

from ._macos_native import MacNative
from ._seamed import SeamedBackend


class MacBackend(SeamedBackend):
    """macOS backend (EXPERIMENTAL — see module docstring)."""

    name = "darwin"

    @property
    def _a11y_unavailable(self):
        """The a11y-unavailable sentence: when the native provider
        exists and reports Accessibility untrusted, the 3b
        undeliverable wording (which names the exact Settings
        path — System Settings → Privacy & Security →
        Accessibility); otherwise the generic sentence. Read-only
        and never raises; it never builds the provider eagerly
        (a provider that was never built cannot be untrusted)."""
        try:
            native = self._mac_native
            if native is not None:
                undeliverable = native._ax_undeliverable()
                if undeliverable is not None:
                    return undeliverable
        except Exception:  # noqa: BLE001 — the generic sentence then
            pass
        return ("Accessibility (the macOS Accessibility API) isn't "
                "available on this system yet — no AXUIElement seam "
                "could be reached, so no controls were read.")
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
        self._mac_native = None  # lazy MacNative, built on first use

    # -- password verdict: AXSecureTextField role --------------------

    def _password_verdict(self, el):
        role = None
        if isinstance(el, dict):
            # An empty role/control_type means the role could not
            # be read (the provider emits "" exactly then) — it
            # must fall through to UNKNOWN, never read as a
            # readable non-secure role.
            role = el.get("role") or el.get("control_type") or None
            verdict = el.get("is_password")
            if isinstance(verdict, bool):
                return verdict
        else:
            role = getattr(el, "role", None) or getattr(
                el, "control_type", None)
            if role is None:
                # A live AX element object (no .role attribute):
                # ask the provider for its role through
                # kAXRoleAttribute — AXSecureTextField → True, a
                # readable non-secure role → False, an unreadable
                # role → None (UNKNOWN, never False). Never raises;
                # no frameworks → None.
                try:
                    native = self._native()
                    available, _reason = native.frameworks_available()
                    if available:
                        return native.ax_password_verdict(el)
                except Exception:  # noqa: BLE001 — unknown verdict
                    return None
                return None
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

    def _native(self):
        """The lazy native provider (``core/platform/_macos_native.py``).
        Building it imports nothing — pyobjc loads only when a
        method needs it, and only when no explicit seam was injected
        (injected test seams still win: ``_grab`` tries seams before
        ``_os_*``)."""
        if self._mac_native is None:
            self._mac_native = MacNative()
        return self._mac_native

    def _os_windows(self, method: str, *args, **kw):
        """Mac Phase 3b: delegate to the native windows provider
        (NSWorkspace + AXUIElement, CG window number as hwnd).
        Frameworks absent → (False, None), the Phase 2 refusal,
        so ``window_control`` raises the honest unavailable
        sentence. Injected test seams still win: the mixin tries
        seams before ``_os_windows``, and this builds the lazy
        provider only on the no-seam path — availability is first
        probed on a throwaway provider, so a seam-served call
        never even builds the stored one (a Phase 3a test pins
        that)."""
        native = self._mac_native
        if native is None:
            probe = MacNative()
            available, _reason = probe.frameworks_available()
            if not available:
                return False, None
            self._mac_native = probe
            native = probe
        return native.windows(method, *args, **kw)

    def _os_a11y(self, method: str, *args, **kw):
        """Mac Phase 3c: delegate to the native accessibility
        provider (AXUIElement tree/find/click/set_value/focused/
        element_at). Same lazy pattern as _os_windows:
        availability is first probed on a throwaway provider, so
        a seam-served call never even builds the stored one.
        Frameworks absent or Accessibility untrusted →
        (False, None); the mixin phrases the unavailable
        sentence, which names the Settings path when the refusal
        is the trust gate (see _a11y_unavailable). Injected test
        seams still win: the mixin tries seams before _os_a11y."""
        native = self._mac_native
        if native is None:
            probe = MacNative()
            available, _reason = probe.frameworks_available()
            if not available:
                return False, None
            self._mac_native = probe
            native = probe
        return native.a11y(method, *args, **kw)

    def _os_input(self, method: str, *args, **kw):
        """Mac Phase 3d: delegate to the native input provider
        (Quartz CGEvent type/hotkey/mouse, trust-gated — see
        ``core/platform/_macos_native.py``). Same lazy pattern as
        _os_windows/_os_a11y: availability is first probed on a
        throwaway provider, so a seam-served call never even
        builds the stored one. Frameworks absent → (False, None),
        the Phase 2 refusal, so the caller phrases the honest
        unavailable sentence. Accessibility untrusted (or the
        trust probe unavailable) → (True, undeliverable sentence)
        from the provider — the input is refused, never silently
        dropped. Injected test seams still win: the mixin tries
        seams before _os_input."""
        native = self._mac_native
        if native is None:
            probe = MacNative()
            available, _reason = probe.frameworks_available()
            if not available:
                return False, None
            self._mac_native = probe
            native = probe
        return native.input(method, *args, **kw)

    def _os_grab(self, full_screen: bool = False):
        """Mac Phase 3a: delegate to the native screenshot provider
        (``CGWindowListCreateImage`` + ``CGPreflightScreenCaptureAccess``
        denial detection). Frameworks absent → (False, None), the
        Phase 2 refusal, so ``capture_screen`` raises the honest
        unavailable sentence. A denied Screen Recording grant
        raises ``ScreenRecordingDeniedError`` (a ``RuntimeError``)
        with the exact Settings path — the grab's failure surfaces
        through ``capture_screen``, per the Area 4 contract — and
        no wallpaper frame is ever returned."""
        native = self._native()
        available, _reason = native.frameworks_available()
        if not available:
            return False, None
        image = native.grab(full_screen=full_screen)
        if image is None:
            return False, None
        return True, image

    # -- capture geometry from the native provider (fallback only) --
    #
    # The base implementations answer from the seams first
    # (screenshot / input / windows), then from _os_windows — which
    # 3b wires to the native provider. These overrides add the
    # native provider as the LAST fallback so that, on the no-seam
    # path, screen_size / virtual_bounds / foreground_window_rect
    # agree with the image _os_grab just took (otherwise
    # capture_screen would record cropped=False for a real crop,
    # and the geometry record would lie). Any seam — and 3b's
    # windows seam in particular — supersedes them, because the
    # base is always tried first.

    def screen_size(self):
        size = super().screen_size()
        if size is not None:
            return size
        try:
            return self._native().screen_size()
        except Exception:  # noqa: BLE001 — unknown size
            return None

    def virtual_bounds(self):
        # A seam wins (same order as the base: screenshot, then
        # input). The base's own fallback derives bounds from
        # screen_size, which would hide the provider's true
        # multi-display union — so the provider is asked before
        # falling back to the base.
        for area in ("screenshot", "input"):
            handled, bounds = self._call(area, "virtual_bounds")
            if handled and bounds:
                return tuple(int(v) for v in bounds)
        try:
            bounds = self._native().virtual_bounds()
        except Exception:  # noqa: BLE001 — unknown bounds
            bounds = None
        if bounds is not None:
            return bounds
        return super().virtual_bounds()

    def foreground_window_rect(self):
        rect = super().foreground_window_rect()
        if rect is not None:
            return rect
        # An injected screenshot seam may itself report the
        # foreground rect it crops to (optional seam method —
        # MacNative provides it); the lazy native provider is the
        # last fallback. 3b's windows seam supersedes both,
        # because the base is always tried first.
        seam = self._seam("screenshot")
        if seam is not None:
            fn = seam.get("foreground_window_rect_pixels") \
                if isinstance(seam, dict) else getattr(
                    seam, "foreground_window_rect_pixels", None)
            if callable(fn):
                try:
                    rect = fn()
                except Exception:  # noqa: BLE001 — unknown rect
                    rect = None
                if rect is not None:
                    return tuple(int(v) for v in rect)
        try:
            return self._native().foreground_window_rect_pixels()
        except Exception:  # noqa: BLE001 — unknown rect
            return None
