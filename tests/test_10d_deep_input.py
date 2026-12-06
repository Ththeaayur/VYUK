"""Phase 10d — deep input: the unified input ladder, key-hold and
modifier+drag compositions, per-app rung memory.

Lab honesty: Windows input is SendInput-gated, so the live legs
run against the same fake windll the D6 suite uses (what the lab
proves is what production ASKS SendInput to do, never the Windows
ABI itself), and the ladder logic runs against a scripted fake
executor. Real Windows behaviour — a rung landing in a real game
or pro app, UIPI refusal against a real elevated process, the
field-check proofs — stays field work and is not claimed here.

Stdlib unittest only. Every module attribute patched here is
restored (addCleanup / tearDown), so this suite cannot poison
later suites in the same process.
"""

import ctypes
import json
import tempfile
import time
import unittest
from ctypes import wintypes
from pathlib import Path
from unittest import mock

from core import failsafe
from core import tool_outcome as outcome_mod
from core.desktop import control_input
from core.desktop import control_plus_files
from core.desktop import cursor_input
from core.desktop import input_ladder as ladder
from core.funnel.tool_classification import (
    _FREE_BY_DESIGN, _gate_action)
from core.funnel.tools_gate_tier import _tool_tier
from core.funnel.tools_handlers_limits import _TOOL_DEADLINE_CLASS


# ---------------------------------------------------------------------------
# Fake Windows input (D6 pattern, extended: scan codes recorded too)
# ---------------------------------------------------------------------------

class _FakeKeybd(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _FakeMouseIn(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _FakeUnion(ctypes.Union):
    _fields_ = [("mi", _FakeMouseIn), ("ki", _FakeKeybd),
                ("_pad", ctypes.c_byte * 32)]


class _FakeInput(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _FakeUnion)]


class _FakeUser32:
    """Records keyboard SendInput calls as (vk, scan, flags);
    key-ups for VKs in fail_key_up_vks are refused (accepted 0).
    MapVirtualKeyW answers a scan code for every VK (30), so the
    scan-code rung is drivable headless."""

    def __init__(self):
        self.events = []
        self.fail_key_up_vks = set()
        self.fail_key_down_vks = set()

    def SendInput(self, n, inputs, size):
        # The product ALWAYS passes an array of INPUT structs, but
        # a single event may arrive byref — decode both, as D6
        # does. Returns the count accepted before the first
        # refusal (the real SendInput contract).
        if isinstance(inputs, ctypes.Array):
            for i in range(n):
                ev = ctypes.cast(inputs,
                                 ctypes.POINTER(_FakeInput))[i]
                vk, scan, flags = (ev.u.ki.wVk, ev.u.ki.wScan,
                                   ev.u.ki.dwFlags)
                key_up = bool(flags & 0x0002)
                self.events.append((vk, scan, flags))
                if key_up and vk in self.fail_key_up_vks:
                    return i
                if not key_up and vk in self.fail_key_down_vks:
                    return i
            return n
        ev = ctypes.cast(inputs, ctypes.POINTER(_FakeInput)).contents
        vk, scan, flags = ev.u.ki.wVk, ev.u.ki.wScan, ev.u.ki.dwFlags
        key_up = bool(flags & 0x0002)
        self.events.append((vk, scan, flags))
        if key_up and vk in self.fail_key_up_vks:
            return 0
        if not key_up and vk in self.fail_key_down_vks:
            return 0
        return n

    def MapVirtualKeyW(self, vk, _map_type):
        return 30

    def VkKeyScanW(self, _ch):
        return 0x41  # 'A', no shift


class _FakeWindll:
    def __init__(self, user32):
        self.user32 = user32


def _is_windows_patches(testcase, *modules):
    for mod in modules:
        patcher = mock.patch.object(mod, "_is_windows",
                                    return_value=True)
        patcher.start()
        testcase.addCleanup(patcher.stop)


class _WindowsInputCase(unittest.TestCase):
    """Fake-windll base: SendInput is recorded, never sent."""

    def setUp(self):
        self.fake = _FakeUser32()
        self._had_windll = hasattr(ctypes, "windll")
        self._old_windll = getattr(ctypes, "windll", None)
        ctypes.windll = _FakeWindll(self.fake)
        self._patchers = [
            mock.patch.object(control_input, "_routed_backend",
                              return_value=None),
            mock.patch.object(control_input, "_input_blocked",
                              return_value=None),
            mock.patch.object(control_input, "_expectation_refusal",
                              return_value=None),
        ]
        for patcher in self._patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        _is_windows_patches(self, control_input, cursor_input)
        self._old_keyboard_backend = failsafe._keyboard
        failsafe.reset()
        failsafe.clear_pressed_registry()
        self.addCleanup(self._restore_failsafe)

    def _restore_failsafe(self):
        if self._had_windll:
            ctypes.windll = self._old_windll
        else:
            try:
                del ctypes.windll
            except AttributeError:
                pass
        failsafe._keyboard = self._old_keyboard_backend
        failsafe.reset()
        failsafe.clear_pressed_registry()
        control_input._HELD_KEYS.clear()


# ---------------------------------------------------------------------------
# The resolver (shared by press_hotkey / hold_key / the ladder)
# ---------------------------------------------------------------------------

class ResolverTests(unittest.TestCase):
    def test_named_keys_and_letters_resolve_vk(self):
        presses, err = control_input._resolve_hotkey_presses(
            ["ctrl", "c"])
        self.assertIsNone(err)
        self.assertEqual(len(presses), 2)
        self.assertEqual(presses[0][0][0][0], "vk")
        self.assertEqual(presses[0][0][0][1], 0x11)  # ctrl
        self.assertEqual(presses[1][0][0][1], 0x43)  # c

    def test_unknown_key_refuses_with_nothing_resolved(self):
        presses, err = control_input._resolve_hotkey_presses(
            ["boguskeyname"])
        self.assertIsNone(presses)
        self.assertIn("Unknown key name", err)

    def test_punctuation_falls_back_to_vk_table_off_windows(self):
        # Layout APIs answer nothing off Windows, so '-' takes the
        # VK-table fallback — today's press_hotkey behaviour,
        # preserved verbatim by the extraction.
        presses, err = control_input._resolve_hotkey_presses(["-"])
        self.assertIsNone(err)
        self.assertEqual(presses[0][0][0][0], "vk")

    def test_force_scancode_refuses_when_no_scan_code(self):
        # Off Windows MapVirtualKeyW answers nothing, so the
        # force-scancode rung refuses instead of mistyping.
        presses, err = control_input._resolve_hotkey_presses(
            ["ctrl"], force_scancode=True)
        self.assertIsNone(presses)
        self.assertIn("no scan code", err)

    def test_press_hotkey_unchanged_after_extraction(self):
        # Off Windows the platform refusal comes first (resolution
        # errors surface only on Windows); the resolver itself
        # still refuses the unknown key — see
        # test_unknown_key_refuses_with_nothing_resolved.
        self.assertIn("isn't available on this Linux system",
                      control_input.press_hotkey("boguskeyname"))


# ---------------------------------------------------------------------------
# The silent-drop signature (pure)
# ---------------------------------------------------------------------------

class SilentDropTests(unittest.TestCase):
    def test_signature(self):
        self.assertTrue(ladder.is_silent_drop(True, 5, 5, False))
        # A hub refusal is a delivery failure, not a silent drop.
        self.assertFalse(ladder.is_silent_drop(True, 4, 5, False))
        self.assertFalse(ladder.is_silent_drop(False, 0, 5, False))
        # A change is not a drop, whatever the counts say.
        self.assertFalse(ladder.is_silent_drop(True, 5, 5, True))
        # Garbage inputs fail closed (no step-up).
        self.assertFalse(ladder.is_silent_drop(True, "x", 5, False))


class AttemptOrderTests(unittest.TestCase):
    def test_default_order_weakest_first(self):
        self.assertEqual(
            ladder.plan_attempt_order("click"),
            ["uia", "vk", "timing"])
        self.assertEqual(
            ladder.plan_attempt_order("hotkey"),
            ["vk", "scancode", "timing"])
        self.assertEqual(
            ladder.plan_attempt_order("type"), ["typing-ladder"])

    def test_remembered_rung_starts_then_stronger_then_weaker(self):
        self.assertEqual(
            ladder.plan_attempt_order("hotkey", {"duration_s": 1},
                                      "scancode"),
            ["scancode", "timing", "vk"])

    def test_cross_call_hold_drops_the_timing_rung(self):
        self.assertEqual(
            ladder.plan_attempt_order("hold", {"duration_s": None}),
            ["vk", "scancode"])
        self.assertEqual(
            ladder.plan_attempt_order("hold", {"duration_s": 3}),
            ["vk", "scancode", "timing"])


# ---------------------------------------------------------------------------
# run_ladder against a scripted fake executor
# ---------------------------------------------------------------------------

class _FakeExecutor:
    """attempt() returns the scripted record per rung, and records
    which rungs were actually attempted (a rung must never be
    attempted twice, and must never be attempted after a stop)."""

    def __init__(self, script):
        self.script = script  # rung -> dict
        self.called = []

    def attempt(self, rung, action, params, expect):
        self.called.append(rung)
        rec = dict(self.script[rung])
        rec.setdefault("rung", rung)
        rec.setdefault("delivered", True)
        rec.setdefault("accepted", 1)
        rec.setdefault("total", 1)
        rec.setdefault("verdict", "met")
        rec.setdefault("channel", "screen-diff")
        rec.setdefault("changed", True)
        rec.setdefault("note", "fake %s landed" % rung)
        return rec


def _memory(tmpdir):
    return ladder.RungMemory(Path(tmpdir) / "input_rungs.json")


class RunLadderTests(unittest.TestCase):
    def test_first_rung_lands(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = _memory(tmp)
            ex = _FakeExecutor({"vk": {"verdict": "met"}})
            out = ladder.run_ladder(
                "hotkey", {"keys": "w"}, executor=ex, memory=mem,
                app="Game")
            self.assertEqual(out.outcome, "landed")
            self.assertEqual(out.rung, "vk")
            self.assertEqual(ex.called, ["vk"])
            self.assertEqual(mem.remembered("Game", "hotkey"), "vk")

    def test_silent_drop_steps_up_and_names_the_rung(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = _memory(tmp)
            ex = _FakeExecutor({
                "vk": {"verdict": "not-met", "changed": False,
                       "channel": "screen-diff",
                       "note": "vk sent, screen unchanged"},
                "scancode": {"verdict": "met", "changed": True},
            })
            out = ladder.run_ladder(
                "hotkey", {"keys": "w"}, executor=ex, memory=mem,
                app="Game")
            self.assertEqual(out.outcome, "landed")
            self.assertEqual(out.rung, "scancode")
            self.assertEqual(ex.called, ["vk", "scancode"])
            self.assertIn("scan-code", str(out))
            self.assertEqual(mem.remembered("Game", "hotkey"),
                             "scancode")

    def test_all_rungs_drop_halts_with_names_and_reason(self):
        ex = _FakeExecutor({
            "vk": {"verdict": "not-met", "changed": False,
                   "note": "vk: screen unchanged"},
            "scancode": {"verdict": "not-met", "changed": False,
                         "note": "scancode: screen unchanged"},
            "timing": {"verdict": "not-met", "changed": False,
                       "note": "timing: screen unchanged"},
        })
        out = ladder.run_ladder("hotkey", {"keys": "w"}, executor=ex,
                                app="RawGame")
        self.assertEqual(out.outcome, "halted")
        self.assertIsNone(out.rung)
        self.assertEqual(ex.called, ["vk", "scancode", "timing"])
        text = str(out)
        self.assertIn("RawGame", text)
        self.assertIn("virtual-key", text)
        self.assertIn("scan-code", text)
        self.assertIn("nothing is claimed as done", text)

    def test_delivery_failure_stops_without_stepping_up(self):
        ex = _FakeExecutor({
            "vk": {"delivered": False, "accepted": 0,
                   "verdict": "not-met",
                   "note": "SendInput refused the event"},
            "scancode": {"verdict": "met"},
        })
        out = ladder.run_ladder("hotkey", {"keys": "w"}, executor=ex,
                                app="Game")
        self.assertEqual(out.outcome, "delivery_failed")
        self.assertEqual(ex.called, ["vk"])  # never stepped up

    def test_unverifiable_stops_without_resending(self):
        ex = _FakeExecutor({
            "vk": {"verdict": "unverifiable", "channel": "none",
                   "changed": False,
                   "note": "no channel available"},
            "scancode": {"verdict": "met"},
        })
        out = ladder.run_ladder("hotkey", {"keys": "w"}, executor=ex,
                                app="Game")
        self.assertEqual(out.outcome, "unverified")
        self.assertEqual(ex.called, ["vk"])  # no double-press
        self.assertIn("not confirmed", str(out))

    def test_remembered_rung_starts_the_climb(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = _memory(tmp)
            mem.record("Game", "hotkey", "scancode", True)
            ex = _FakeExecutor({"scancode": {"verdict": "met"}})
            out = ladder.run_ladder(
                "hotkey", {"keys": "w"}, executor=ex, memory=mem,
                app="Game")
            self.assertEqual(out.rung, "scancode")
            self.assertEqual(ex.called, ["scancode"])

    def test_failed_remembered_rung_is_stepped_past(self):
        # A remembered rung that silently drops is NOT cleared
        # mid-climb — the climb steps past it, and the rung that
        # DOES land becomes the new record (the stale record is
        # only cleared when every rung fails; see the next test).
        with tempfile.TemporaryDirectory() as tmp:
            mem = _memory(tmp)
            mem.record("Game", "hotkey", "scancode", True)
            ex = _FakeExecutor({
                "scancode": {"verdict": "not-met", "changed": False},
                "timing": {"verdict": "not-met", "changed": False},
                "vk": {"verdict": "met"},
            })
            out = ladder.run_ladder(
                "hotkey", {"keys": "w"}, executor=ex, memory=mem,
                app="Game")
            self.assertEqual(out.outcome, "landed")
            self.assertEqual(out.rung, "vk")
            self.assertEqual(ex.called,
                             ["scancode", "timing", "vk"])
            self.assertEqual(mem.remembered("Game", "hotkey"), "vk")

    def test_full_failure_clears_the_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = _memory(tmp)
            mem.record("Game", "hotkey", "scancode", True)
            ex = _FakeExecutor({
                "scancode": {"verdict": "not-met", "changed": False},
                "timing": {"verdict": "not-met", "changed": False},
                "vk": {"verdict": "not-met", "changed": False},
            })
            out = ladder.run_ladder(
                "hotkey", {"keys": "w"}, executor=ex, memory=mem,
                app="Game")
            self.assertEqual(out.outcome, "halted")
            self.assertIsNone(mem.remembered("Game", "hotkey"))

    def test_partial_delivery_halts_instead_of_resending(self):
        ex = _FakeExecutor({
            "vk": {"delivered": True, "accepted": 2, "total": 5,
                   "verdict": "not-met", "changed": True,
                   "note": "2 of 5 events accepted"},
        })
        out = ladder.run_ladder("hotkey", {"keys": "w"}, executor=ex,
                                app="Game")
        self.assertEqual(out.outcome, "halted")
        self.assertIn("half-delivered", str(out))
        self.assertEqual(ex.called, ["vk"])

    def test_executor_raising_reads_as_delivery_failure(self):
        class _Raising:
            def attempt(self, *a):
                raise RuntimeError("boom")

        out = ladder.run_ladder("hotkey", {"keys": "w"},
                                executor=_Raising(), app="Game")
        self.assertEqual(out.outcome, "delivery_failed")
        self.assertIn("boom", str(out))

    def test_halt_message_names_each_attempt(self):
        attempts = [
            {"rung": "vk", "delivered": True, "verdict": "not-met",
             "channel": "screen-diff", "note": "vk: unchanged"},
            {"rung": "scancode", "delivered": False,
             "verdict": "not-met", "channel": "none",
             "note": "SendInput refused"},
        ]
        text = ladder.halt_message("Game", "hotkey", attempts)
        self.assertIn("Game", text)
        self.assertIn("virtual-key", text)
        self.assertIn("scan-code", text)
        self.assertIn("vk: unchanged", text)
        self.assertIn("SendInput refused", text)


# ---------------------------------------------------------------------------
# Pre-flight (injected probes — no OS calls)
# ---------------------------------------------------------------------------

class PreflightTests(unittest.TestCase):
    def _probes(self, **over):
        probes = {
            "failsafe": lambda: None,
            "password": lambda: None,
            "expectation": lambda: None,
            "foreground": lambda: {"pid": 1234, "title": "Game",
                                   "proc": "game.exe"},
            "foreground_title": lambda: "Game",
            "diagnose": lambda pid: {"blocked": False},
            "is_windows": lambda: True,
        }
        probes.update(over)
        return probes

    def test_clean_preflight_passes(self):
        refusal, _notes = ladder.preflight(
            "click", title="Game", _probes=self._probes())
        self.assertIsNone(refusal)

    def test_failsafe_trip_refuses_first(self):
        refusal, _ = ladder.preflight(
            "click", _probes=self._probes(
                failsafe=lambda: "failsafe tripped"))
        self.assertIn("failsafe", refusal)

    def test_password_gate_type_only(self):
        refusal, _ = ladder.preflight(
            "type", _probes=self._probes(
                password=lambda: "password field"))
        self.assertIn("password", refusal)
        refusal, _ = ladder.preflight(
            "click", _probes=self._probes(
                password=lambda: "password field"))
        self.assertIsNone(refusal)

    def test_uipi_blocked_refuses_with_the_diagnosis(self):
        refusal, _ = ladder.preflight(
            "click", _probes=self._probes(
                diagnose=lambda pid: {
                    "blocked": True,
                    "reason": "target runs elevated"}))
        self.assertIn("elevated", refusal)

    def test_unknown_pid_on_windows_refuses_blind(self):
        refusal, _ = ladder.preflight(
            "click", _probes=self._probes(
                foreground=lambda: {"pid": None, "title": None,
                                    "proc": None}))
        self.assertIn("blind", refusal)

    def test_anti_cheat_assertion_refuses_before_anything(self):
        refusal, _ = ladder.preflight(
            "click", title="Valorant", anti_cheat=True,
            _probes=self._probes(is_windows=lambda: False))
        self.assertIsNotNone(refusal)
        self.assertIn("anti-cheat", refusal)

    def test_competitive_assertion_refuses(self):
        refusal, _ = ladder.preflight(
            "click", title="Ranked Game", competitive=True,
            _probes=self._probes(is_windows=lambda: False))
        self.assertIsNotNone(refusal)

    def test_unasserted_title_passes_with_a_note(self):
        refusal, notes = ladder.preflight(
            "click", title="Notepad",
            _probes=self._probes(is_windows=lambda: False))
        self.assertIsNone(refusal)

    def test_no_title_skips_the_wall_with_a_note(self):
        refusal, notes = ladder.preflight(
            "click", _probes=self._probes(
                is_windows=lambda: False,
                foreground_title=lambda: ""))
        self.assertIsNone(refusal)
        self.assertTrue(any("Anti-cheat check skipped" in n
                            for n in notes))

    def test_focus_expectation_refuses(self):
        refusal, _ = ladder.preflight(
            "click", _probes=self._probes(
                expectation=lambda: "foreground changed"))
        self.assertIn("foreground changed", refusal)


# ---------------------------------------------------------------------------
# Per-app rung memory (temp dir only)
# ---------------------------------------------------------------------------

class RungMemoryTests(unittest.TestCase):
    def test_record_and_remember_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = ladder.RungMemory(Path(tmp) / "input_rungs.json")
            self.assertIsNone(mem.remembered("Game", "hotkey"))
            mem.record("Game", "hotkey", "scancode", True)
            self.assertEqual(mem.remembered("Game", "hotkey"),
                             "scancode")
            # A fresh instance on the same path reads it back.
            mem2 = ladder.RungMemory(Path(tmp) / "input_rungs.json")
            self.assertEqual(mem2.remembered("Game", "hotkey"),
                             "scancode")

    def test_clear_on_failed_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = ladder.RungMemory(Path(tmp) / "input_rungs.json")
            mem.record("Game", "hotkey", "scancode", True)
            mem.record("Game", "hotkey", None, False)
            self.assertIsNone(mem.remembered("Game", "hotkey"))

    def test_unknown_rung_never_remembered(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = ladder.RungMemory(Path(tmp) / "input_rungs.json")
            mem.record("Game", "hotkey", "driver", True)
            self.assertIsNone(mem.remembered("Game", "hotkey"))

    def test_corrupt_file_set_aside_and_noted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input_rungs.json"
            path.write_text("{not json", encoding="utf-8")
            mem = ladder.RungMemory(path)
            self.assertTrue(mem.corrupt_noted)
            self.assertIsNone(mem.remembered("Game", "hotkey"))
            self.assertTrue(
                Path(str(path) + ".corrupt").exists())
            # The memory still works after the set-aside.
            mem.record("Game", "hotkey", "vk", True)
            self.assertEqual(mem.remembered("Game", "hotkey"), "vk")

    def test_entries_capped_oldest_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = ladder.RungMemory(Path(tmp) / "input_rungs.json")
            old_max = ladder.RungMemory.MAX_ENTRIES
            ladder.RungMemory.MAX_ENTRIES = 3
            try:
                for i in range(5):
                    mem.record("App%d" % i, "hotkey", "vk", True)
                self.assertEqual(len(mem._data), 3)
            finally:
                ladder.RungMemory.MAX_ENTRIES = old_max


# ---------------------------------------------------------------------------
# hold_key / release_key (fake windll)
# ---------------------------------------------------------------------------

class HoldKeyTests(_WindowsInputCase):
    def test_press_hotkey_unknown_key_refusal_unchanged(self):
        # The extraction proof, Windows-side: with the platform
        # check passing, press_hotkey still refuses an unknown
        # key through the shared resolver, before anything is sent.
        self.assertIn("Unknown key name",
                      control_input.press_hotkey("boguskeyname"))
        self.assertEqual(self.fake.events, [])

    def test_timed_hold_presses_releases_and_reports_unverified(self):
        msg = control_input.hold_key("w", 0.1)
        self.assertTrue(outcome_mod.is_outcome(msg))
        self.assertFalse(msg.verified)
        self.assertEqual(
            str(msg),
            "Held w for 0.1 s (sent — whether the app acted on it "
            "was not confirmed.)")
        self.assertEqual(self.fake.events,
                         [(0x57, 0, 0), (0x57, 0, 0x0002)])
        self.assertEqual(failsafe.tracked_pressed(), [])

    def test_duration_bounds_refused_not_clamped(self):
        self.assertIn("between 0.1 and 10",
                      control_input.hold_key("w", 99))
        self.assertIn("between 0.1 and 10",
                      control_input.hold_key("w", 0.05))
        self.assertEqual(self.fake.events, [])

    def test_lock_keys_refused(self):
        self.assertIn("lock keys are state toggles",
                      control_input.hold_key("caps_lock", 1))
        self.assertEqual(self.fake.events, [])

    def test_unknown_key_and_bad_mode_refused(self):
        self.assertIn("Unknown key name",
                      control_input.hold_key("boguskeyname", 1))
        self.assertIn("Unknown hold mode",
                      control_input.hold_key("w", 1, mode="bogus"))
        self.assertEqual(self.fake.events, [])

    def test_down_failure_releases_the_partial_combo(self):
        # 'c' key-down refused: 'ctrl' must come back up.
        self.fake.fail_key_down_vks = {0x43}
        msg = control_input.hold_key("ctrl+c", 0.1)
        self.assertIn("Could not hold", msg)
        # ctrl key-up (0x11, KEYEVENTF_KEYUP) was sent.
        self.assertIn((0x11, 0, 0x0002), self.fake.events)
        self.assertEqual(failsafe.tracked_pressed(), [])

    def test_release_failure_names_the_stuck_key(self):
        self.fake.fail_key_up_vks = {0x57}
        msg = control_input.hold_key("w", 0.1)
        # The note names the key by its display name (VK 0x57),
        # as the D6 press_hotkey note does for ctrl.
        self.assertIn("release of VK 0x57 failed", msg)
        self.assertIn(("key", "VK 0x57"), failsafe.tracked_pressed())

    def test_trip_mid_hold_releases_early(self):
        calls = {"n": 0}

        def _blocked():
            calls["n"] += 1
            return None if calls["n"] == 1 else "failsafe tripped"

        with mock.patch.object(control_input, "_input_blocked",
                               side_effect=_blocked):
            msg = control_input.hold_key("w", 5)
        self.assertIn("failsafe tripped", msg)
        self.assertIn((0x57, 0, 0x0002), self.fake.events)
        self.assertEqual(failsafe.tracked_pressed(), [])

    def test_scancode_mode_sends_scan_events(self):
        with mock.patch.object(control_input, "_scan_for_vk",
                               return_value=30):
            msg = control_input.hold_key("a", 0.1, mode="scancode")
        self.assertTrue(outcome_mod.is_outcome(msg))
        # Scan-code events carry VK 0, scan 30, SCANCODE flag.
        downs = [e for e in self.fake.events if not (e[2] & 2)]
        self.assertEqual(downs, [(0, 30, 0x0008)])
        ups = [e for e in self.fake.events if e[2] & 2]
        self.assertEqual(ups, [(0, 30, 0x0008 | 0x0002)])

    def test_indefinite_hold_until_release_key(self):
        msg = control_input.hold_key("w")
        self.assertIn("Holding w", str(msg))
        # The failsafe registry holds the display name, not the
        # VK int (same as D6's ("key", "ctrl")).
        self.assertIn(("key", "VK 0x57"), failsafe.tracked_pressed())
        self.assertIn((0x57, 0, 0), self.fake.events)
        self.assertNotIn((0x57, 0, 0x0002), self.fake.events)
        released = control_input.release_key("w")
        self.assertIn("was held by VYUK", released)
        self.assertIn((0x57, 0, 0x0002), self.fake.events)
        self.assertEqual(failsafe.tracked_pressed(), [])

    def test_watchdog_auto_releases_an_abandoned_hold(self):
        with mock.patch.object(control_input, "MAX_HOLD_S", 0.3):
            control_input.hold_key("w")
            time.sleep(0.8)
        self.assertIn((0x57, 0, 0x0002), self.fake.events)
        self.assertEqual(failsafe.tracked_pressed(), [])
        self.assertEqual(control_input._HELD_KEYS, {})

    def test_release_of_unheld_key_is_a_named_rescue(self):
        msg = control_input.release_key("w")
        self.assertIn("not recorded as held", msg)
        self.assertIn((0x57, 0, 0x0002), self.fake.events)


# ---------------------------------------------------------------------------
# modifier_drag (patched drag_mouse + fake windll)
# ---------------------------------------------------------------------------

class ModifierDragTests(_WindowsInputCase):
    def setUp(self):
        super().setUp()
        self.drag_calls = []

        def _fake_drag(x1, y1, x2, y2, steps=20, step_ms=10.0):
            self.drag_calls.append((x1, y1, x2, y2, steps, step_ms))
            return outcome_mod.unverified(
                "Dragged from (%d, %d) to (%d, %d)." % (x1, y1, x2, y2),
                "no drop-landing observation exists")

        patcher = mock.patch.object(
            control_plus_files, "drag_mouse", _fake_drag)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(
            control_plus_files, "_input_blocked", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(
            control_plus_files, "_is_windows", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_modifier_held_across_the_drag_then_released(self):
        msg = control_plus_files.modifier_drag("shift", 10, 10, 20, 20)
        self.assertTrue(outcome_mod.is_outcome(msg))
        self.assertFalse(msg.verified)  # drag_mouse's unverified kept
        self.assertIn("with shift held during the drag", str(msg))
        self.assertEqual(self.drag_calls, [(10, 10, 20, 20, 20, 10.0)])
        # shift (0x10) down, then up — in that order around the drag.
        self.assertEqual(self.fake.events,
                         [(0x10, 0, 0), (0x10, 0, 0x0002)])
        self.assertEqual(failsafe.tracked_pressed(), [])

    def test_timing_kwargs_pass_through_to_drag(self):
        control_plus_files.modifier_drag("shift", 0, 0, 5, 5,
                                         steps=40, step_ms=25.0)
        self.assertEqual(self.drag_calls,
                         [(0, 0, 5, 5, 40, 25.0)])

    def test_drag_failure_still_releases_the_modifier(self):
        with mock.patch.object(
                control_plus_files, "drag_mouse",
                return_value="Could not drag the mouse."):
            msg = control_plus_files.modifier_drag(
                "shift", 10, 10, 20, 20)
        self.assertIn("Could not drag", msg)
        self.assertEqual(self.fake.events,
                         [(0x10, 0, 0), (0x10, 0, 0x0002)])
        self.assertEqual(failsafe.tracked_pressed(), [])

    def test_lock_key_and_unknown_modifier_refused(self):
        self.assertIn("lock keys are state toggles",
                      control_plus_files.modifier_drag(
                          "caps_lock", 0, 0, 1, 1))
        self.assertIn("Unknown key name",
                      control_plus_files.modifier_drag(
                          "boguskeyname", 0, 0, 1, 1))
        self.assertEqual(self.drag_calls, [])
        self.assertEqual(self.fake.events, [])


# ---------------------------------------------------------------------------
# Production executor delivery + verify (no Windows)
# ---------------------------------------------------------------------------

class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.ex = ladder.ProductionExecutor()
        self._patchers = [
            mock.patch.object(
                ladder.ProductionExecutor, "_snapshot",
                return_value=None),
            mock.patch.object(
                ladder.ProductionExecutor, "_screen_image",
                return_value=None),
        ]
        for patcher in self._patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_delivered_prefixes(self):
        self.assertTrue(self.ex._delivered(
            "click", "uia", "Clicked 'Save' (Button) at (10, 10)."))
        self.assertTrue(self.ex._delivered(
            "click", "uia", "Invoked 'Save' (Button)."))
        self.assertFalse(self.ex._delivered(
            "click", "uia", "Could not find 'Save'."))
        self.assertFalse(self.ex._delivered(
            "click", "vk",
            "Clicked (left button), but the input could not be "
            "delivered to the elevated window in front."))
        self.assertTrue(self.ex._delivered(
            "hotkey", "vk", "Pressed hotkey: ctrl+c (sent ...)"))
        self.assertFalse(self.ex._delivered(
            "hotkey", "vk", "Could not press hotkey 'ctrl+c'."))
        self.assertTrue(self.ex._delivered(
            "hold", "vk", "Held w for 3 s (sent ...)"))
        self.assertTrue(self.ex._delivered(
            "drag", "vk", "Dragged from (0, 0) to (5, 5)."))

    def test_type_full_success_is_control_verified(self):
        verdict, channel, changed, _ = self.ex._verify(
            "type", "Typed 5 character(s) into 'Name' (Edit).",
            None, None, "")
        self.assertEqual((verdict, channel, changed),
                         ("met", "control", True))

    def test_type_partial_is_not_met(self):
        verdict, channel, changed, _ = self.ex._verify(
            "type",
            "Typed 3 of 10 character(s) into 'Name' (Edit), then "
            "stopped — the target window changed mid-typing.",
            None, None, "")
        self.assertEqual(verdict, "not-met")
        self.assertTrue(changed)

    def test_no_channel_is_unverifiable(self):
        verdict, channel, changed, _ = self.ex._verify(
            "hotkey", "Pressed hotkey: ctrl+c (sent ...)",
            None, None, "")
        self.assertEqual((verdict, channel), ("unverifiable", "none"))

    def test_expectation_verdict_governs_when_groundable(self):
        with mock.patch(
                "core.desktop.uia_probe.wait_for_effect",
                return_value=("met", "ok")), mock.patch(
                "core.desktop.uia_verify.verify_expectation",
                return_value=("met", "the effect was observed")):
            verdict, channel, changed, detail = self.ex._verify(
                "click", "Clicked 'Save' (Button).", None, None,
                "a dialog titled Save As appears")
        self.assertEqual((verdict, channel, changed),
                         ("met", "expectation", True))
        self.assertIn("Save As", detail)

    def test_expectation_not_met_is_not_met(self):
        with mock.patch(
                "core.desktop.uia_probe.wait_for_effect",
                return_value=("not-met", "nope")), mock.patch(
                "core.desktop.uia_verify.verify_expectation",
                return_value=("not-met", "deadline passed")):
            verdict, channel, changed, _ = self.ex._verify(
                "click", "Clicked 'Save' (Button).", None, None,
                "a dialog titled Save As appears")
        self.assertEqual((verdict, channel), ("not-met", "expectation"))


# ---------------------------------------------------------------------------
# input_attempt: argument validation + Windows-only refusal
# ---------------------------------------------------------------------------

class InputAttemptTests(unittest.TestCase):
    def test_unknown_action_refused(self):
        self.assertIn("Unknown ladder action",
                      ladder.input_attempt("teleport"))

    def test_missing_params_refused_before_platform(self):
        self.assertIn("needs text",
                      ladder.input_attempt("type", text=""))
        self.assertIn("needs x and y",
                      ladder.input_attempt("click"))
        self.assertIn("needs keys",
                      ladder.input_attempt("hotkey", keys=""))
        self.assertIn("needs x1",
                      ladder.input_attempt("drag", x1=1))
        self.assertIn("needs keys",
                      ladder.input_attempt("hold", keys=""))
        self.assertIn("between 0.1 and 10",
                      ladder.input_attempt("hold", keys="w",
                                           duration_s=99))

    def test_refuses_off_windows(self):
        # This Linux box is not Windows: the ladder refuses
        # outright instead of pretending its rungs apply.
        self.assertIn("Windows-only",
                      ladder.input_attempt("click", x=1, y=2))
        self.assertIn("Windows-only",
                      ladder.input_attempt("type", text="hi"))


# ---------------------------------------------------------------------------
# Wiring: classification, limits, gates
# ---------------------------------------------------------------------------

class WiringTests(unittest.TestCase):
    def test_new_tools_classified_hands(self):
        for name in ("hold_key", "release_key", "modifier_drag",
                     "input_attempt"):
            self.assertEqual(_FREE_BY_DESIGN.get(name), "hands", name)

    def test_new_tools_in_the_input_deadline_class(self):
        for name in ("hold_key", "release_key", "modifier_drag",
                     "input_attempt"):
            self.assertEqual(_TOOL_DEADLINE_CLASS.get(name), "input",
                             name)

    def test_hold_key_shares_the_hotkey_confirm_gate(self):
        self.assertTrue(_gate_action("hold_key", {"keys": "alt+f4"}))
        self.assertTrue(_gate_action("hold_key", {"keys": "win+r"}))
        self.assertFalse(_gate_action("hold_key", {"keys": "w"}))

    def test_input_attempt_gates_per_action(self):
        self.assertTrue(_gate_action(
            "input_attempt", {"action": "hotkey", "keys": "alt+f4"}))
        self.assertFalse(_gate_action(
            "input_attempt", {"action": "hotkey", "keys": "w"}))
        self.assertFalse(_gate_action(
            "input_attempt", {"action": "click", "x": 1, "y": 2}))

    def test_tiers_mirror_the_gates(self):
        self.assertEqual(_tool_tier("hold_key", {"keys": "alt+f4"}), 2)
        self.assertEqual(_tool_tier("hold_key", {"keys": "w"}), 1)
        self.assertEqual(_tool_tier(
            "input_attempt", {"action": "hotkey", "keys": "alt+f4"}),
            2)
        self.assertEqual(_tool_tier(
            "input_attempt", {"action": "click", "x": 1, "y": 2}), 1)
        self.assertEqual(_tool_tier(
            "input_attempt", {"action": "type", "text": "hi"}), 1)


if __name__ == "__main__":
    unittest.main()
