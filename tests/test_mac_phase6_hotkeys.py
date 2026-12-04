"""Mac Phase 6, Group B — Global hotkeys on Mac.

Tests for the CGEventTap backend: combo translation (key names ->
modifier mask + macOS keycode), the reserved-combo refusals, the
tap's register/fire/unregister against fake frameworks, the
Accessibility trust refusal, tap-creation failure, and the daemon
wiring (start -> backend "mac", fire -> callbacks, stop -> clean).

Linux-tested only (faked frameworks + instance-seam patching) —
a hotkey actually firing on a real Mac stays UNVERIFIED (D-MAC-6).
"""

import sys
import types
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.desktop import hotkeys as hk  # noqa: E402
from core.platform import _macos_hotkeys as mac_hotkeys  # noqa: E402
from core import macos_permissions as perms  # noqa: E402

KEY_DOWN = mac_hotkeys._KCG_EVENT_KEY_DOWN
KEY_UP = mac_hotkeys._KCG_EVENT_KEY_UP
FLAGS_CHANGED = mac_hotkeys._KCG_EVENT_FLAGS_CHANGED
TAP_DISABLED_TIMEOUT = mac_hotkeys._KCG_EVENT_TAP_DISABLED_BY_TIMEOUT
CTRL = mac_hotkeys._KCG_FLAG_MASK_CONTROL
SHIFT = mac_hotkeys._KCG_FLAG_MASK_SHIFT
ALT = mac_hotkeys._KCG_FLAG_MASK_ALTERNATE
CMD = mac_hotkeys._KCG_FLAG_MASK_COMMAND


# -- fake frameworks ---------------------------------------------------
# The same shape the real load builds (Quartz / CoreFoundation /
# ApplicationServices), recording every call so the suite can prove
# what the tap asked macOS to do. CFRunLoopRun returns at once —
# the tap thread never blocks under test.

class _FakeQuartz:
    def __init__(self, tap_none=False):
        self.tap_none = tap_none
        self.created = []  # (tap, place, options, mask, callback, refcon)
        self.callback = None
        self.enabled = []  # (port, enabled)

    def CGEventTapCreate(self, tap, place, options, mask, callback, refcon):
        self.created.append((tap, place, options, mask, callback, refcon))
        self.callback = callback
        if self.tap_none:
            return None
        return types.SimpleNamespace(name="tap-port")

    def CGEventTapEnable(self, port, enabled):
        self.enabled.append((port, enabled))

    def CGEventGetIntegerValueField(self, event, field):
        if field == mac_hotkeys._KCG_KEYBOARD_EVENT_KEYCODE:
            return event.keycode
        if field == mac_hotkeys._KCG_KEYBOARD_EVENT_AUTOREPEAT:
            return event.autorepeat
        return 0

    def CGEventGetFlags(self, event):
        return event.flags


class _FakeCoreFoundation:
    def __init__(self):
        self.sources = []
        self.added = []
        self.run_calls = 0
        self.stopped = []
        self.invalidated = []
        self.kCFRunLoopCommonModes = "kCFRunLoopCommonModes"

    def CFMachPortCreateRunLoopSource(self, allocator, port, order):
        source = types.SimpleNamespace(port=port)
        self.sources.append(source)
        return source

    def CFRunLoopAddSource(self, run_loop, source, mode):
        self.added.append((run_loop, source, mode))

    def CFRunLoopGetCurrent(self):
        return "fake-run-loop"

    def CFRunLoopRun(self):
        self.run_calls += 1

    def CFRunLoopStop(self, run_loop):
        self.stopped.append(run_loop)

    def CFMachPortInvalidate(self, port):
        self.invalidated.append(port)


class _FakeApplicationServices:
    def __init__(self, trusted=True, probe=True):
        self.trusted = trusted
        self.probe = probe  # False: no AXIsProcessTrusted symbol at all
        self.probed = 0
        if probe:
            self.AXIsProcessTrusted = self._trusted

    def _trusted(self):
        self.probed += 1
        return self.trusted


def _fake_frameworks(trusted=True, tap_none=False, probe=True):
    return types.SimpleNamespace(
        Quartz=_FakeQuartz(tap_none=tap_none),
        CoreFoundation=_FakeCoreFoundation(),
        ApplicationServices=_FakeApplicationServices(
            trusted=trusted, probe=probe),
    )


def _event(keycode, flags, autorepeat=0):
    return types.SimpleNamespace(
        keycode=keycode, flags=flags, autorepeat=autorepeat)


def _tap_with(combos, trusted=True, tap_none=False):
    """A tap with `combos` registered, started on fake frameworks.
    Returns (tap, frameworks, pressed, released)."""
    pressed, released = [], []
    tap = mac_hotkeys.MacHotkeyTap(
        on_press=pressed.append, on_release=released.append,
        frameworks=_fake_frameworks(trusted=trusted, tap_none=tap_none))
    for action, keys in combos.items():
        ok, reason = tap.register(action, keys)
        assert ok, f"{action} refused: {reason}"
    return tap, tap._frameworks, pressed, released


def _key_event_for(keys, autorepeat=0):
    """A fake key event for a combo, via the real translation."""
    spec, error = mac_hotkeys.combo_to_tap_spec(keys)
    assert spec is not None, error
    mask, keycode = spec
    return _event(keycode, mask, autorepeat)


# -- combo translation ---------------------------------------------------

class TestComboTranslation:
    def test_keycodes_spot_check(self):
        # kVK_ANSI_* values (HIToolbox/Events.h), pinned literally.
        table = mac_hotkeys._KEYCODE_FOR_KEY
        assert table["n"] == 0x2D
        assert table["s"] == 0x01
        assert table["m"] == 0x2E
        assert table["space"] == 0x31
        assert table["p"] == 0x23
        assert table["q"] == 0x0C
        assert table["tab"] == 0x30
        assert table["escape"] == 0x35
        assert table["up"] == 0x7E
        assert table["down"] == 0x7D
        assert table["left"] == 0x7B
        assert table["right"] == 0x7C
        assert table["3"] == 0x14
        assert table["4"] == 0x15
        assert table["5"] == 0x17

    def test_normalize_aliases(self):
        assert mac_hotkeys.normalize_combo({" "}) == frozenset({"space"})
        assert mac_hotkeys.normalize_combo({"OPTION", "N"}) == frozenset({"alt", "n"})
        assert mac_hotkeys.normalize_combo({"Command", "Space"}) == frozenset({"cmd", "space"})
        assert mac_hotkeys.normalize_combo({"ESC"}) == frozenset({"escape"})
        assert mac_hotkeys.normalize_combo({"Enter"}) == frozenset({"return"})
        assert mac_hotkeys.normalize_combo("Ctrl+Shift+N") == frozenset({"ctrl", "shift", "n"})
        assert mac_hotkeys.normalize_combo(set()) is None
        assert mac_hotkeys.normalize_combo("") is None

    def test_display(self):
        assert mac_hotkeys.combo_display({"ctrl", "shift", "n"}) == "Ctrl+Shift+N"
        assert mac_hotkeys.combo_display({"ctrl", "alt", "p"}) == "Ctrl+Option+P"
        assert mac_hotkeys.combo_display({"cmd", "space"}) == "Cmd+Space"
        # macOS menu order is Control, Option, Shift, Command —
        # Option before Command.
        assert mac_hotkeys.combo_display({"cmd", "alt", "escape"}) == "Option+Cmd+Escape"
        assert mac_hotkeys.combo_display({"ctrl", "up"}) == "Ctrl+Up"

    def test_spec_ok(self):
        spec, error = mac_hotkeys.combo_to_tap_spec({"ctrl", "shift", "n"})
        assert error == ""
        assert spec == (CTRL | SHIFT, 0x2D)

    def test_spec_no_modifier_refused(self):
        spec, error = mac_hotkeys.combo_to_tap_spec({"n"})
        assert spec is None
        assert "no modifier" in error
        assert "N" in error

    def test_spec_no_key_refused(self):
        spec, error = mac_hotkeys.combo_to_tap_spec({"ctrl", "shift"})
        assert spec is None
        assert "no key" in error

    def test_spec_two_keys_refused(self):
        spec, error = mac_hotkeys.combo_to_tap_spec({"ctrl", "n", "m"})
        assert spec is None
        assert "more than one key" in error
        assert "m" in error and "n" in error

    def test_spec_unknown_key_refused(self):
        spec, error = mac_hotkeys.combo_to_tap_spec({"ctrl", "bogus"})
        assert spec is None
        assert "bogus" in error
        assert "no macOS keycode" in error


# -- reserved combos -------------------------------------------------------

class TestReservedCombos:
    def test_every_reserved_combo_refused_naming_combo_and_owner(self):
        tap = mac_hotkeys.MacHotkeyTap(
            frameworks=_fake_frameworks())
        for combo, owner in mac_hotkeys.RESERVED_COMBOS.items():
            ok, reason = tap.register("test-action", combo)
            assert not ok, f"{combo} should be refused"
            display = mac_hotkeys.combo_display(combo)
            assert display in reason, reason
            assert owner in reason, reason
            assert "will not override" in reason

    def test_vyuk_mac_combos_not_reserved(self):
        tap = mac_hotkeys.MacHotkeyTap(
            frameworks=_fake_frameworks())
        for action, keys in hk._MAC_HOTKEYS.items():
            ok, reason = tap.register(action, keys)
            assert ok, f"{action} {keys} refused: {reason}"

    def test_reserved_table_self_consistent(self):
        # Every reserved combo must resolve to a real tap spec —
        # a typo'd key name in the table would be a silent hole.
        for combo in mac_hotkeys.RESERVED_COMBOS:
            spec, error = mac_hotkeys.combo_to_tap_spec(combo)
            assert spec is not None, f"{combo}: {error}"


# -- the tap: register / fire / unregister ---------------------------------

class TestTapRegisterFire:
    def test_register_fire_unregister_round_trip(self):
        tap, fw, pressed, released = _tap_with(
            {"ptt": {"ctrl", "shift", "n"}})
        ok, reason = tap.start()
        assert ok, reason
        try:
            assert tap.is_running
            event = _key_event_for({"ctrl", "shift", "n"})
            # Key-down fires and is swallowed (None = consumed).
            assert fw.Quartz.callback(None, KEY_DOWN, event, None) is None
            assert pressed == ["ptt"]
            # Key-up fires the release and is swallowed too.
            assert fw.Quartz.callback(None, KEY_UP, event, None) is None
            assert released == ["ptt"]
            # Unregister: the same key now passes through untouched.
            ok, reason = tap.unregister("ptt")
            assert ok, reason
            assert fw.Quartz.callback(None, KEY_DOWN, event, None) is event
            assert pressed == ["ptt"]
        finally:
            tap.stop()

    def test_non_matching_key_passes_through(self):
        tap, fw, pressed, released = _tap_with(
            {"ptt": {"ctrl", "shift", "n"}})
        ok, reason = tap.start()
        assert ok, reason
        try:
            # Wrong key, right modifiers.
            event = _key_event_for({"ctrl", "shift", "x"})
            assert fw.Quartz.callback(None, KEY_DOWN, event, None) is event
            # Right key, wrong modifiers (ctrl only).
            event = _key_event_for({"ctrl", "n"})
            assert fw.Quartz.callback(None, KEY_DOWN, event, None) is event
            # Right key + modifiers, plus an extra modifier: no match
            # (exact modifier match, the RegisterHotKey rule).
            event = _key_event_for({"ctrl", "shift", "cmd", "n"})
            assert fw.Quartz.callback(None, KEY_DOWN, event, None) is event
            assert pressed == [] and released == []
        finally:
            tap.stop()

    def test_autorepeat_is_not_an_edge(self):
        tap, fw, pressed, released = _tap_with(
            {"ptt": {"ctrl", "shift", "n"}})
        ok, reason = tap.start()
        assert ok, reason
        try:
            event = _key_event_for({"ctrl", "shift", "n"}, autorepeat=1)
            assert fw.Quartz.callback(None, KEY_DOWN, event, None) is event
            assert pressed == []
        finally:
            tap.stop()

    def test_other_actions_fire(self):
        tap, fw, pressed, released = _tap_with({
            "screen": {"ctrl", "shift", "s"},
            "mute": {"ctrl", "shift", "m"},
            "summon": {"ctrl", "shift", "space"},
        })
        ok, reason = tap.start()
        assert ok, reason
        try:
            for action, keys in (("screen", {"ctrl", "shift", "s"}),
                                 ("mute", {"ctrl", "shift", "m"}),
                                 ("summon", {"ctrl", "shift", "space"})):
                event = _key_event_for(keys)
                assert fw.Quartz.callback(None, KEY_DOWN, event, None) is None
            assert pressed == ["screen", "mute", "summon"]
        finally:
            tap.stop()

    def test_duplicate_combo_refused_naming_owner(self):
        tap = mac_hotkeys.MacHotkeyTap(
            frameworks=_fake_frameworks())
        ok, _ = tap.register("ptt", {"ctrl", "shift", "n"})
        assert ok
        ok, reason = tap.register("screen", {"ctrl", "shift", "n"})
        assert not ok
        assert "Ctrl+Shift+N" in reason
        assert "'ptt'" in reason
        assert "will not register one combo twice" in reason

    def test_same_action_reregister_is_idempotent(self):
        tap = mac_hotkeys.MacHotkeyTap(
            frameworks=_fake_frameworks())
        ok, reason = tap.register("ptt", {"ctrl", "shift", "n"})
        assert ok
        ok, reason = tap.register("ptt", {"ctrl", "shift", "n"})
        assert ok
        assert reason == "already registered"
        assert tap.registered_combos() == {"ptt": "Ctrl+Shift+N"}

    def test_unregister_unknown_refused(self):
        tap = mac_hotkeys.MacHotkeyTap(
            frameworks=_fake_frameworks())
        ok, reason = tap.unregister("nope")
        assert not ok
        assert "'nope'" in reason

    def test_start_records_tap_shape(self):
        tap, fw, _pressed, _released = _tap_with(
            {"ptt": {"ctrl", "shift", "n"}})
        ok, reason = tap.start()
        assert ok, reason
        try:
            quartz, cf = fw.Quartz, fw.CoreFoundation
            assert len(quartz.created) == 1
            tap_loc, place, options, mask, _cb, _ref = quartz.created[0]
            assert tap_loc == mac_hotkeys._KCG_SESSION_EVENT_TAP
            assert place == mac_hotkeys._KCG_HEAD_INSERT_EVENT_TAP
            assert options == mac_hotkeys._KCG_EVENT_TAP_OPTION_DEFAULT
            assert mask == (1 << KEY_DOWN) | (1 << KEY_UP)
            assert len(cf.sources) == 1
            assert len(cf.added) == 1
            assert cf.added[0][0] == "fake-run-loop"
            assert cf.added[0][2] == "kCFRunLoopCommonModes"
            assert (tap._tap, True) in quartz.enabled
            assert cf.run_calls == 1
        finally:
            tap.stop()

    def test_timeout_event_reenables(self):
        tap, fw, pressed, _released = _tap_with(
            {"ptt": {"ctrl", "shift", "n"}})
        ok, reason = tap.start()
        assert ok, reason
        try:
            event = _event(0, 0)
            enabled_before = len(fw.Quartz.enabled)
            result = fw.Quartz.callback(
                None, TAP_DISABLED_TIMEOUT, event, None)
            assert result is event
            assert len(fw.Quartz.enabled) == enabled_before + 1
            assert fw.Quartz.enabled[-1] == (tap._tap, True)
            assert pressed == []
        finally:
            tap.stop()

    def test_non_key_event_passes_through(self):
        tap, fw, pressed, _released = _tap_with(
            {"ptt": {"ctrl", "shift", "n"}})
        ok, reason = tap.start()
        assert ok, reason
        try:
            event = _event(0, 0)
            assert fw.Quartz.callback(
                None, FLAGS_CHANGED, event, None) is event
            assert pressed == []
        finally:
            tap.stop()

    def test_stop_cleans_up(self):
        tap, fw, _pressed, _released = _tap_with(
            {"ptt": {"ctrl", "shift", "n"}})
        ok, reason = tap.start()
        assert ok, reason
        port = tap._tap
        tap.stop()
        assert not tap.is_running
        assert (port, False) in fw.Quartz.enabled
        assert fw.CoreFoundation.stopped == ["fake-run-loop"]
        assert fw.CoreFoundation.invalidated == [port]
        # Second stop is a no-op, not an error.
        tap.stop()
        assert fw.CoreFoundation.invalidated == [port]

    def test_broken_action_never_kills_tap(self):
        def _boom(action):
            raise RuntimeError("action exploded")

        tap = mac_hotkeys.MacHotkeyTap(
            on_press=_boom, on_release=_boom,
            frameworks=_fake_frameworks())
        ok, _ = tap.register("ptt", {"ctrl", "shift", "n"})
        assert ok
        ok, reason = tap.start()
        assert ok, reason
        try:
            event = _key_event_for({"ctrl", "shift", "n"})
            assert tap._frameworks.Quartz.callback(
                None, KEY_DOWN, event, None) is None
            assert tap.is_running
        finally:
            tap.stop()


# -- trust / availability ----------------------------------------------------

class TestTapTrust:
    def test_untrusted_refuses_with_settings_path(self):
        fw = _fake_frameworks(trusted=False)
        tap = mac_hotkeys.MacHotkeyTap(frameworks=fw)
        ok, reason = tap.start()
        assert not ok
        assert "System Settings" in reason
        assert "Privacy & Security" in reason
        assert "Accessibility" in reason
        assert fw.ApplicationServices.probed == 1
        # No tap was ever created.
        assert fw.Quartz.created == []
        assert not tap.is_running

    def test_trust_unprobed_refuses(self):
        fw = _fake_frameworks(trusted=True, probe=False)
        tap = mac_hotkeys.MacHotkeyTap(frameworks=fw)
        ok, reason = tap.start()
        assert not ok
        assert "could not be verified" in reason
        assert fw.Quartz.created == []

    def test_frameworks_absent_refuses(self):
        # On this Linux box there is no Quartz to load.
        tap = mac_hotkeys.MacHotkeyTap(frameworks=None)
        ok, reason = tap.start()
        assert not ok
        assert "pyobjc" in reason
        assert not tap.is_running

    def test_tap_creation_null_refuses_naming_input_monitoring(self):
        fw = _fake_frameworks(trusted=True, tap_none=True)
        tap = mac_hotkeys.MacHotkeyTap(frameworks=fw)
        ok, reason = tap.start()
        assert not ok
        assert "Input Monitoring" in reason
        assert "System Settings" in reason
        assert "Privacy & Security" in reason
        assert not tap.is_running

    def test_start_twice_refused(self):
        tap, _fw, _p, _r = _tap_with({"ptt": {"ctrl", "shift", "n"}})
        ok, reason = tap.start()
        assert ok, reason
        try:
            ok, reason = tap.start()
            assert not ok
            assert "already running" in reason
        finally:
            tap.stop()

    def test_input_monitoring_hint(self):
        assert perms.input_monitoring_denied_hint("darwin") is not None
        hint = perms.input_monitoring_denied_hint("darwin")
        # The module's wording convention, as for the other hints:
        # the Settings path, then "turn on VYUK".
        assert "System Settings → Privacy & Security → Input Monitoring" in hint
        assert "turn on VYUK" in hint
        assert perms.input_monitoring_denied_hint("win32") is None
        assert perms.input_monitoring_denied_hint("linux") is None


# -- daemon wiring ------------------------------------------------------------

class TestDaemonWiring:
    def _daemon_with_fake(self, monkeypatch, trusted=True, tap_none=False):
        fw = _fake_frameworks(trusted=trusted, tap_none=tap_none)
        daemon = hk.HotkeyDaemon()
        daemon._mac_frameworks = fw
        monkeypatch.setattr(daemon, "_use_mac_backend", lambda: True)
        monkeypatch.setattr(daemon, "_use_win32_backend", lambda: False)
        return daemon, fw

    def _press(self, daemon, fw, keys, autorepeat=0):
        event = _key_event_for(keys, autorepeat=autorepeat)
        return fw.Quartz.callback(None, KEY_DOWN, event, None)

    def _release(self, daemon, fw, keys):
        event = _key_event_for(keys)
        return fw.Quartz.callback(None, KEY_UP, event, None)

    def test_daemon_start_mac_backend(self, monkeypatch):
        daemon, fw = self._daemon_with_fake(monkeypatch)
        daemon.start()
        try:
            assert daemon._backend == "mac"
            assert daemon._mac_tap is not None
            assert daemon._mac_tap.registered_combos() == {
                "ptt": "Ctrl+Shift+N",
                "screen": "Ctrl+Shift+S",
                "mute": "Ctrl+Shift+M",
                "summon": "Ctrl+Shift+Space",
                "panic": "Ctrl+Option+P",
            }
        finally:
            daemon.stop()

    def test_daemon_fires_callbacks(self, monkeypatch):
        daemon, fw = self._daemon_with_fake(monkeypatch)
        calls = []
        daemon.on_ptt_start = lambda: calls.append("ptt_start")
        daemon.on_ptt_stop = lambda: calls.append("ptt_stop")
        daemon.on_screen_capture = lambda: calls.append("screen")
        daemon.on_toggle_mute = lambda: calls.append("mute")
        daemon.on_summon = lambda: calls.append("summon")
        daemon.start()
        try:
            assert self._press(daemon, fw, {"ctrl", "shift", "n"}) is None
            assert self._release(daemon, fw, {"ctrl", "shift", "n"}) is None
            assert self._press(daemon, fw, {"ctrl", "shift", "s"}) is None
            assert self._press(daemon, fw, {"ctrl", "shift", "m"}) is None
            assert self._press(daemon, fw, {"ctrl", "shift", "space"}) is None
            # A held combo repeats as autorepeat key-downs, which
            # the tap filters — summon fires once, not per repeat.
            event = _key_event_for({"ctrl", "shift", "space"}, autorepeat=1)
            assert fw.Quartz.callback(None, KEY_DOWN, event, None) is event
            assert self._release(daemon, fw, {"ctrl", "shift", "space"}) is None
            assert calls == ["ptt_start", "ptt_stop", "screen", "mute",
                             "summon"]
        finally:
            daemon.stop()

    def test_daemon_panic_trips_failsafe_first(self, monkeypatch):
        daemon, fw = self._daemon_with_fake(monkeypatch)
        order = []
        daemon.on_panic = lambda: order.append("callback")
        with mock.patch("core.failsafe.trip_now") as trip:
            trip.side_effect = lambda reason: order.append("trip")
            daemon.start()
            try:
                assert self._press(daemon, fw, {"ctrl", "alt", "p"}) is None
            finally:
                daemon.stop()
        assert order == ["trip", "callback"]
        trip.assert_called_once_with("panic hotkey")

    def test_daemon_stop_clears_backend(self, monkeypatch):
        daemon, fw = self._daemon_with_fake(monkeypatch)
        daemon.start()
        assert daemon._backend == "mac"
        tap = daemon._mac_tap
        port = tap._tap
        daemon.stop()
        assert daemon._backend is None
        assert daemon._mac_tap is None
        assert not tap.is_running
        assert fw.CoreFoundation.invalidated == [port]

    def test_daemon_untrusted_mac_stays_unavailable(self, monkeypatch):
        daemon, fw = self._daemon_with_fake(monkeypatch, trusted=False)
        daemon.start()
        try:
            assert daemon._backend is None
            assert daemon._mac_tap is None
        finally:
            daemon.stop()

    def test_mac_panic_combo_is_not_break(self):
        # Mac keyboards have no Break/Pause key: panic is
        # Ctrl+Option+P on Mac, Ctrl+Alt+Break on Windows.
        assert hk._MAC_HOTKEYS["panic"] == {"ctrl", "alt", "p"}
        assert hk._WIN32_HOTKEYS[5][0] == "panic"
        assert hk._WIN32_HOTKEYS[5][2] == 0x13  # VK_PAUSE, Windows only

    def test_daemon_mac_and_win32_combos_cover_same_actions(self):
        assert set(hk._MAC_HOTKEYS) == {"ptt", "screen", "mute", "summon", "panic"}
        assert {entry[0] for entry in hk._WIN32_HOTKEYS.values()} == set(hk._MAC_HOTKEYS)


# -- import safety --------------------------------------------------------------

class TestImportSafety:
    def test_import_headless_no_mac_modules(self):
        assert "Quartz" not in sys.modules
        assert "AppKit" not in sys.modules
        assert "ApplicationServices" not in sys.modules
        assert "CoreFoundation" not in sys.modules
        import core.platform._macos_hotkeys as fresh
        import core.desktop.hotkeys as fresh_hk
        assert fresh.MacHotkeyTap is not None
        assert fresh_hk.HotkeyDaemon is not None
        assert "Quartz" not in sys.modules
        assert "ApplicationServices" not in sys.modules
        assert "CoreFoundation" not in sys.modules
