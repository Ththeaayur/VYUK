"""
Global Hotkey Daemon for Voice AI Assistant.
Registers system-wide hotkeys so VYUK can be triggered from any application.
"""

import sys
import threading
from collections.abc import Callable

# Combo tables (v5.42, H14): one definition per action, shared by the
# combo dispatch (key-name sets) and the Windows RegisterHotKey
# backend (modifier mask + virtual-key code), so the two can
# never drift apart. The panic combo is Ctrl+Alt+Break
# (VK_PAUSE 0x13 to Win32).
_PTT_KEYS = {"ctrl", "shift", "n"}
_SCREEN_KEYS = {"ctrl", "shift", "s"}
_MUTE_KEYS = {"ctrl", "shift", "m"}
_SUMMON_KEYS = {"ctrl", "shift", "space"}
_PANIC_KEYS = {"ctrl", "alt", "pause"}

_MOD_CONTROL = 0x0002
_MOD_ALT = 0x0001
_MOD_SHIFT = 0x0004
_MOD_NOREPEAT = 0x4000
_WM_HOTKEY = 0x0312
_WM_QUIT = 0x0012

# Win32 hotkey id -> action name (RegisterHotKey backend).
_WIN32_HOTKEYS = {
    1: ("ptt", _MOD_CONTROL | _MOD_SHIFT | _MOD_NOREPEAT, 0x4E),      # N
    2: ("screen", _MOD_CONTROL | _MOD_SHIFT | _MOD_NOREPEAT, 0x53),   # S
    3: ("mute", _MOD_CONTROL | _MOD_SHIFT | _MOD_NOREPEAT, 0x4D),     # M
    4: ("summon", _MOD_CONTROL | _MOD_SHIFT | _MOD_NOREPEAT, 0x20),   # Space
    5: ("panic", _MOD_CONTROL | _MOD_ALT | _MOD_NOREPEAT, 0x13),      # Pause/Break
}

# Mac combos (Mac Phase 6 Group B): the same five actions, as
# key-name sets for core/platform/_macos_hotkeys.py. Mac
# keyboards have no Break/Pause key, so panic is Ctrl+Option+P
# on Mac instead of Ctrl+Alt+Break — documented in the Phase 6
# Group B record; the field check can revisit the choice.
_MAC_HOTKEYS = {
    "ptt": {"ctrl", "shift", "n"},
    "screen": {"ctrl", "shift", "s"},
    "mute": {"ctrl", "shift", "m"},
    "summon": {"ctrl", "shift", "space"},
    "panic": {"ctrl", "alt", "p"},
}


class HotkeyDaemon:
    """
    Registers global hotkeys that work even when the window is not focused.
    Hotkeys:
        Ctrl+Shift+N  -> toggle push-to-talk
        Ctrl+Shift+S  -> capture screen and send to assistant
        Ctrl+Shift+M  -> toggle mute
        Ctrl+Shift+Space -> summon / hide the main window (v4.1)
        Ctrl+Alt+Break (Pause) -> panic stop (v5.42, H14)
        (on Mac the panic combo is Ctrl+Option+P — Mac keyboards
        have no Break key; Mac Phase 6 Group B)

    Backends (v5.42, Mac Phase 6 Group B): on Windows the combos go through the Win32
    RegisterHotKey API, so the OS CONSUMES them — they no longer also
    reach the foreground app (a raw key listener never suppressed,
    so Ctrl+Shift+N used to open a Chrome incognito window too).
    RegisterHotKey is per-combo, unlike a listener's all-or-nothing
    `suppress`. RegisterHotKey owns Windows hotkeys outright: when
    registration fails there is no fallback listener — global
    hotkeys are honestly unavailable, never silently half-working.
    On macOS the same five combos go through a CGEventTap
    (core/platform/_macos_hotkeys.py): the tap swallows a matched
    key event, so the combo is consumed the same way, and key-up
    is visible natively, so push-to-talk release needs no polling.
    A combo that conflicts with a macOS system shortcut, or one
    VYUK already owns, is refused with the combo named.
    Accessibility trust is required for the tap; untrusted, the
    hotkeys refuse honestly with the Settings path. Off Windows
    and macOS there is no hotkey backend in this build.
    The daemon stays policy-free for every action EXCEPT panic
    (v5.46, programme item 5, A3): _fire trips the failsafe
    itself, on this daemon's own thread, BEFORE invoking the
    window's panic callback — a frozen GUI must not be able to
    delay the stop by queueing it behind a stuck event loop.
    """

    def __init__(self):
        self._running = False
        self._pressed = set()
        self._ptt_active = False
        self._summon_active = False
        self._panic_active = False
        # Tier 5 L36: edge-trigger state for screen/mute (see
        # _handle_press) — holding the combo must not re-fire.
        self._screen_active = False
        self._mute_active = False
        # Tier 5 M7: every Win32 pump thread id, not just the
        # latest — stop() must quit all of them.
        self._win32_thread_ids: list[int] = []
        # Tier 5 M8: combo names whose registration collided.
        self._win32_failed: list[str] = []
        # Which backend is live: "win32", "mac", or None. Tests read this
        # and can force a backend by patching _use_win32_backend /
        # _start_win32_backend on the instance (and the _use_mac_backend /
        # _start_mac_backend pair for the Mac tap).
        self._backend: str | None = None
        self._win32_thread_id: int | None = None
        # Mac CGEventTap backend (Mac Phase 6 Group B): the live tap,
        # or None. _mac_frameworks is the test seam — tests inject
        # fake frameworks here; production leaves it None (the tap
        # loads pyobjc lazily).
        self._mac_tap = None
        self._mac_frameworks = None

        # Callbacks — wired up by the main window
        self.on_ptt_start: Callable[[], None] | None = None
        self.on_ptt_stop: Callable[[], None] | None = None
        self.on_screen_capture: Callable[[], None] | None = None
        self.on_toggle_mute: Callable[[], None] | None = None
        self.on_summon: Callable[[], None] | None = None
        self.on_panic: Callable[[], None] | None = None

    # -- backend selection (fakeable seams for the suite) ------------

    def _use_win32_backend(self) -> bool:
        """True on Windows, where RegisterHotKey should own the combos."""
        return sys.platform.startswith("win")

    def _use_mac_backend(self) -> bool:
        """True on macOS, where a CGEventTap should own the combos."""
        return sys.platform == "darwin"

    def start(self):
        """Starts the global hotkey listener in a background thread.

        Windows via RegisterHotKey, macOS via a CGEventTap. Anywhere
        else — or when registration fails — global hotkeys are
        honestly unavailable: there is no fallback listener.
        """
        # Tier 5 M7: idempotent — a second start() used to spawn a
        # second pump thread registering the same hotkey ids, so
        # every hotkey fired twice (and stop() only quit the
        # latest thread, leaking the first).
        if self._backend is not None and self._running:
            return
        self._running = True
        self._ptt_active = False
        self._summon_active = False
        self._panic_active = False
        self._screen_active = False
        self._mute_active = False
        if self._use_win32_backend():
            try:
                if self._start_win32_backend():
                    self._backend = "win32"
                    print("[Hotkeys] Global hotkeys registered via "
                          "RegisterHotKey (consumed by the OS): "
                          "Ctrl+Shift+N (PTT), Ctrl+Shift+S (Screen), "
                          "Ctrl+Shift+M (Mute), Ctrl+Shift+Space "
                          "(Summon), Ctrl+Alt+Break (Panic)")
                    if self._win32_failed:
                        print("[Hotkeys] Could not register (already "
                              "owned by another app): "
                              + ", ".join(self._win32_failed))
                    return
            except Exception as e:  # noqa: BLE001 — unavailable, never die
                print(f"[Hotkeys] RegisterHotKey backend failed ({e}) "
                      "— global hotkeys are unavailable on this system.")
            self._backend = None
            return
        if self._use_mac_backend():
            try:
                if self._start_mac_backend():
                    self._backend = "mac"
                    print("[Hotkeys] Global hotkeys registered via "
                          "CGEventTap (consumed by the tap): "
                          "Ctrl+Shift+N (PTT), Ctrl+Shift+S (Screen), "
                          "Ctrl+Shift+M (Mute), Ctrl+Shift+Space "
                          "(Summon), Ctrl+Option+P (Panic)")
                    return
            except Exception as e:  # noqa: BLE001 — unavailable, never die
                print(f"[Hotkeys] CGEventTap backend failed ({e}) "
                      "— global hotkeys are unavailable on this system.")
            self._backend = None
            return
        print("[Hotkeys] Global hotkeys are not available on this "
              "system (RegisterHotKey is a Windows API).")

    # -- shared dispatch (the Win32 backend lands here) --------------

    def _fire(self, action: str):
        """Invoke the callback registered for `action`, if any.
        A broken callback must never kill the listener thread.

        PANIC (v5.46, programme item 5, A3): both panic paths —
        the RegisterHotKey backend's _dispatch_win32 and the
        combo dispatch's _handle_press — funnel through here,
        so when the action is "panic" the failsafe is tripped
        FIRST, on the hotkey daemon's thread (guarded lazy
        import, in the hands' precedent: a failsafe that can't
        be consulted must not break the callback path), and only
        then is the window's on_panic callback invoked as the
        follow-up (mute / interrupt / caption)."""
        if action == "panic":
            try:
                from .. import failsafe  # Phase 3 D3: file now in core/desktop/; failsafe stays flat in core/

                failsafe.trip_now("panic hotkey")
            except Exception:  # noqa: BLE001 — the callback still fires
                pass
        callback = {
            "ptt_start": self.on_ptt_start,
            "screen": self.on_screen_capture,
            "mute": self.on_toggle_mute,
            "summon": self.on_summon,
            "panic": self.on_panic,
        }.get(action)
        if callback is not None:
            try:
                callback()
            except Exception:  # noqa: BLE001
                pass

    def _handle_press(self, key_n: str):
        """One normalized key press (the combo dispatch)."""
        if key_n == " ":
            key_n = "space"
        self._pressed.add(key_n)

        if _PTT_KEYS <= self._pressed and not self._ptt_active:
            self._ptt_active = True
            self._fire("ptt_start")
        elif _PANIC_KEYS <= self._pressed and not self._panic_active:
            # Edge-triggered like summon: holding Break must not
            # machine-gun the panic path; it re-arms on release.
            self._panic_active = True
            self._fire("panic")
        elif _SUMMON_KEYS <= self._pressed and not self._summon_active:
            # Edge-triggered: holding the combo must not machine-gun
            # the window toggle; it re-arms when a key is released.
            self._summon_active = True
            self._fire("summon")
        elif _SCREEN_KEYS <= self._pressed and not self._screen_active:
            # Tier 5 L36: edge-triggered like PTT/summon/panic —
            # holding the combo (key repeat) used to machine-gun
            # screen captures on every press event.
            self._screen_active = True
            self._fire("screen")
        elif _MUTE_KEYS <= self._pressed and not self._mute_active:
            self._mute_active = True
            self._fire("mute")

    def _handle_release(self, key_n: str):
        """One normalized key release (the combo dispatch)."""
        if key_n == " ":
            key_n = "space"
        self._pressed.discard(key_n)

        # Only stop PTT if one of the active PTT keys was released
        if self._ptt_active and (key_n in _PTT_KEYS):
            self._ptt_active = False
            if self.on_ptt_stop:
                try:
                    self.on_ptt_stop()
                except Exception:  # noqa: BLE001
                    pass

        if self._summon_active and (key_n in _SUMMON_KEYS):
            self._summon_active = False
        if self._panic_active and (key_n in _PANIC_KEYS):
            self._panic_active = False
        # Tier 5 L36: re-arm screen/mute on release.
        if self._screen_active and (key_n in _SCREEN_KEYS):
            self._screen_active = False
        if self._mute_active and (key_n in _MUTE_KEYS):
            self._mute_active = False

    # -- Windows RegisterHotKey backend -------------------------------
    # The OS consumes a registered combo, so it never reaches the
    # foreground app. Registration and the message pump must live on
    # the SAME thread (the hotkeys are thread-scoped); stop() posts
    # WM_QUIT to that thread and the loop unregisters on the way out.
    # RegisterHotKey reports key-DOWN only: PTT's release is recovered
    # by polling GetAsyncKeyState until the combo lets go.

    def _dispatch_win32(self, hotkey_id: int):
        """One WM_HOTKEY from the Win32 backend (also the suite seam)."""
        entry = _WIN32_HOTKEYS.get(hotkey_id)
        if entry is None:
            return
        action = entry[0]
        if action == "ptt":
            if not self._ptt_active:
                self._ptt_active = True
                self._fire("ptt_start")
                watcher = threading.Thread(
                    target=self._poll_ptt_release_win32, daemon=True,
                    name="HotkeyPTTRelease")
                watcher.start()
        elif action == "panic":
            if not self._panic_active:
                self._panic_active = True
                self._fire("panic")
                self._panic_active = False
        else:
            self._fire(action)

    def _poll_ptt_release_win32(self):
        """Fire on_ptt_stop once Ctrl/Shift/N are no longer all held.

        Voice-control batch (2026-11-16, P1/P2): two races.
        P1 — the loop also exits when stop() clears _running, and
        the old code then fired on_ptt_stop into shutdown (a stop
        for a session that no longer exists). A stop that exits
        because the daemon is stopping fires nothing. P2 — a
        re-press that lands between the last "not held" read and
        the stop was swallowed (WM_HOTKEY saw _ptt_active still
        True and ignored it), so the user held the keys with the
        mic muted until they released and pressed again. The
        not-held read is re-checked once, immediately, before
        the break — keys held again mean the same hold continues
        and the poller keeps watching. The poll is 20 ms, not
        50, so the stale-read window is smaller.
        """
        def _held():
            try:
                import ctypes

                user32 = ctypes.windll.user32
                vks = (0x11, 0x10, 0x4E)  # VK_CONTROL, VK_SHIFT, 'N'
                return all(user32.GetAsyncKeyState(vk) & 0x8000
                           for vk in vks)
            except Exception:  # noqa: BLE001
                return False

        try:
            while self._running and self._ptt_active:
                threading.Event().wait(0.02)
                if not _held():
                    # Re-check at once: a re-press inside the
                    # poll window must continue the hold, not
                    # lose its start to a stop fired a blink
                    # later (P2).
                    if _held():
                        continue
                    break
        except Exception:  # noqa: BLE001 — release polling is best-effort
            pass
        if not self._running:
            return  # P1: stopping — no stop event into shutdown.
        if self._ptt_active:
            self._ptt_active = False
            if self.on_ptt_stop:
                try:
                    self.on_ptt_stop()
                except Exception:  # noqa: BLE001
                    pass

    def _start_win32_backend(self) -> bool:
        """Register all combos + pump messages on a daemon thread.

        Tier 5 M8: registration is per-combo best-effort, not
        all-or-nothing — one colliding combo used to disable all
        five, including the panic stop. The panic combo is
        attempted last, so it is never the one sacrificed to an
        earlier collision. Returns False only when NO combo
        registered (or ctypes itself failed)."""
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        ready = threading.Event()
        outcome: dict = {}

        class _MSG(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND),
                        ("message", wintypes.UINT),
                        ("wParam", wintypes.WPARAM),
                        ("lParam", wintypes.LPARAM),
                        ("time", wintypes.DWORD),
                        ("pt", wintypes.POINT)]

        def _run():
            # Tier 5 M7: track EVERY pump thread id (stop() quits
            # all of them); _win32_thread_id keeps the latest for
            # existing readers.
            self._win32_thread_id = kernel32.GetCurrentThreadId()
            self._win32_thread_ids.append(self._win32_thread_id)
            registered = []
            failed = []
            # Tier 5 M8: per-combo best-effort, panic attempted
            # last so a collision elsewhere never costs the stop.
            order = sorted(_WIN32_HOTKEYS,
                           key=lambda i: (i == 5, i))
            try:
                for hotkey_id in order:
                    _action, mods, vk = _WIN32_HOTKEYS[hotkey_id]
                    if user32.RegisterHotKey(None, hotkey_id, mods, vk):
                        registered.append(hotkey_id)
                    else:
                        failed.append(_action)
            except Exception as e:  # noqa: BLE001 — reported to start()
                for hotkey_id in registered:
                    try:
                        user32.UnregisterHotKey(None, hotkey_id)
                    except Exception:  # noqa: BLE001
                        pass
                outcome["error"] = e
                ready.set()
                return
            self._win32_failed = failed
            if not registered:
                outcome["error"] = OSError(
                    "RegisterHotKey failed for every combo: "
                    + ", ".join(failed))
                ready.set()
                return
            outcome["ok"] = True
            ready.set()
            msg = _MSG()
            while self._running:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret in (0, -1):  # WM_QUIT or an error: stop pumping
                    break
                if msg.message == _WM_HOTKEY:
                    self._dispatch_win32(int(msg.wParam))
            for hotkey_id in registered:
                try:
                    user32.UnregisterHotKey(None, hotkey_id)
                except Exception:  # noqa: BLE001
                    pass

        t = threading.Thread(target=_run, daemon=True,
                             name="HotkeyDaemonWin32")
        t.start()
        if not ready.wait(timeout=2.0):
            return False
        return bool(outcome.get("ok"))

    # -- macOS CGEventTap backend (Mac Phase 6 Group B) ---------------
    # The same five combos, owned by a Quartz event tap instead of
    # RegisterHotKey: the tap swallows a matched key event, so the
    # combo is consumed the same way, and key-up is visible
    # natively, so push-to-talk release needs no polling loop.

    def _dispatch_mac_press(self, action: str):
        """One matched key-DOWN from the Mac tap (also the suite seam).

        Mirrors _dispatch_win32, minus the PTT release poller: the
        release arrives through _dispatch_mac_release instead."""
        if action == "ptt":
            if not self._ptt_active:
                self._ptt_active = True
                self._fire("ptt_start")
        elif action == "panic":
            if not self._panic_active:
                self._panic_active = True
                self._fire("panic")
                self._panic_active = False
        else:
            self._fire(action)

    def _dispatch_mac_release(self, action: str):
        """One matched key-UP from the Mac tap (also the suite seam).

        Only PTT has release behaviour: the mic stops when the
        combo lets go. Summon/panic re-arm on release, mirroring
        _handle_release."""
        if action == "ptt" and self._ptt_active:
            self._ptt_active = False
            if self.on_ptt_stop:
                try:
                    self.on_ptt_stop()
                except Exception:  # noqa: BLE001
                    pass
        if self._summon_active and action == "summon":
            self._summon_active = False
        if self._panic_active and action == "panic":
            self._panic_active = False

    def _start_mac_backend(self) -> bool:
        """Register the five combos on a CGEventTap + run it.

        Returns False when the tap module, trust, or tap creation
        fails. A refused combo is reported and the rest still
        register, so one conflict never kills the other four
        hotkeys."""
        from ..platform import _macos_hotkeys as mac_hotkeys

        tap = mac_hotkeys.MacHotkeyTap(
            on_press=self._dispatch_mac_press,
            on_release=self._dispatch_mac_release,
            frameworks=self._mac_frameworks)
        for action, keys in _MAC_HOTKEYS.items():
            ok, reason = tap.register(action, keys)
            if not ok:
                print(f"[Hotkeys] Mac hotkey refused: {reason}")
        ok, reason = tap.start()
        if not ok:
            print(f"[Hotkeys] CGEventTap backend failed ({reason}) — "
                  "global hotkeys are unavailable on this system.")
            return False
        self._mac_tap = tap
        return True

    def stop(self):
        self._running = False
        # Voice-control batch (2026-11-16, P1): the edge flags are
        # session state, not daemon state — a stop that leaves
        # _ptt_active set lets the release poller fire on_ptt_stop
        # into shutdown, and leaves summon/panic armed for the
        # next start. Clear all three here; the poller's own
        # _running check is the second half of the same fix.
        self._ptt_active = False
        self._summon_active = False
        self._panic_active = False
        self._screen_active = False
        self._mute_active = False
        if self._backend == "win32":
            # Tier 5 M7: quit EVERY pump thread ever started, not
            # just the latest — the first thread used to keep
            # running with its hotkeys live after "stop".
            try:
                import ctypes

                for _tid in list(self._win32_thread_ids):
                    try:
                        ctypes.windll.user32.PostThreadMessageW(
                            _tid, _WM_QUIT, 0, 0)
                    except Exception:  # noqa: BLE001 — best-effort per thread
                        pass
            except Exception:  # noqa: BLE001
                pass
            self._win32_thread_id = None
            self._win32_thread_ids = []
        if self._backend == "mac" and self._mac_tap is not None:
            try:
                self._mac_tap.stop()
            except Exception:  # noqa: BLE001
                pass
            self._mac_tap = None
        self._backend = None


hotkey_daemon = HotkeyDaemon()
