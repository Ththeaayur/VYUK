"""Proof 4 — 2048 in the browser, headless end-to-end (plan §5b).

The LIVE proof can only happen on the user's real Windows PC with
2048 open in their real browser, which this Linux lab does not have:
there is no Chrome/Chromium/Firefox and no Playwright on this VM
(checked: no browser binary, no playwright module), and installing
one was not requested — the live proof belongs on the user's PC.
So this file proves the composition end-to-end against a SIMULATED
DOM/game — and says so in every test name and docstring. What is
simulated: the browser (a fake ``dom_read`` returns the tile set in
the exact shape the real page.evaluate read returns, and a fake
executor applies arrow keys to a simulated grid with the real 2048
merge rules) and the spawn (deterministic: the first empty cell,
row-major, always a 2 — the real game spawns a 2 or a 4 in a random
empty cell). What is REAL: every line of 9a/9b/Proof-4 code in
between — ``two048_parse_tiles`` validating the tile set,
``two048_best_move`` deciding, ``live_chain`` running observe →
decide → act → verify, the session driver, the caps, the stop flag,
the ledger. A test that passes here proves the chain composes and
the profile is generic (the SAME live_chain as Minesweeper, a
different profile, no chain change); it does NOT prove the real
page reads, the real browser_press lands, or the voice path hears
— those are the field check (§7), still owed.

The merge rules have ONE definition (``two048_apply_move``): the
simulated game enacts them and the driver's verify predicts with
them. That sharing is honest only because the rules are pinned
independently by hand-computed unit tests below (slide order,
merge-once, no double merge, all four directions) — if the
definition were wrong, those tests fail, and the real game's
behaviour is the arbiter at the field check.

- full game: the chain plays to a 512 tile (the profile's win
  tile is 2048; the test overrides it down, like 9c overrides
  the move cap) with per-stage timings recorded and the p95
  checked against the §4e budget (<= 1,000 ms/move).
- no-change move: a key the page ignores is caught by verify
  (nothing changed), retried once, and then lands — and when
  every key is ignored, the chain halts having claimed no move.
- stop word mid-session: no further input is sent after
  "stop playing 2048".
- unreadable DOM mid-session: a tile with an impossible value
  halts the chain.
- caps: the move cap ends the session honestly; the time-cap
  gate is pinned at the gate level.
- never a pixel: the 2048 session makes zero screen grabs, zero
  cursor moves, zero UIPI checks — the DOM is the only reader
  and browser_press the only act.
"""

import copy
import json
import os
import shutil
import statistics
import tempfile
import threading
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import skills_games  # noqa: E402
from core.funnel.tools_registry import tools as registry  # noqa: E402
from core.funnel.toolbox import rank_tools_keyword  # noqa: E402
from core.skills_games_classic import (  # noqa: E402
    two048_apply_move,
    two048_best_move,
    two048_board_status,
    two048_parse_tiles,
)

RECT = (0, 0, 800, 600)
ARROW_KEYS = {"ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"}
KEY_FOR_DIRECTION = {
    "up": "ArrowUp", "left": "ArrowLeft",
    "down": "ArrowDown", "right": "ArrowRight",
}

#: The stated tile for the headless full game. The profile's win
#: tile is 2048; the test overrides it to 512 (the greedy reaches
#: 512 in the deterministic sim — see the pinned move count).
TARGET_TILE = 512


class Simulated2048:
    """A 2048 game as the chain's fake world: the grid, the DOM
    read, and the key receiver.

    ``dom_read`` returns the tile set in the exact shape the
    production page.evaluate read returns (tiles as
    {value, row, col}, 1-based, plus score/over/won flags);
    ``executor`` applies an arrow key through the REAL merge
    rules and spawns deterministically (first empty cell,
    row-major, always a 2). The browser window is simulated
    too: its title is "2048", so the driver's focus check sees
    the game in front, exactly as on a real PC where the tab
    title is "2048".
    """

    def __init__(self, *, ignore_keys=0, corrupt_from=None,
                 block_first_act=False):
        self.grid = [[0] * 4 for _ in range(4)]
        self.score = 0
        self.reads = 0
        self.calls = []  # (tool, key) — every key the chain sent
        self.captures = 0
        self.cursor_moves = 0
        self.integrity_checks = 0
        self.pid_lookups = 0
        self.fence_checks = 0
        self.ignore_keys = ignore_keys
        self.corrupt_from = corrupt_from
        self.block_first_act = block_first_act
        self.act_started = threading.Event()
        self.act_gate = threading.Event()
        self._spawn()
        self._spawn()

    def _spawn(self):
        # Deterministic spawn (labelled simulation choice): the
        # first empty cell, row-major, always a 2. The real
        # game spawns a 2 (90%) or a 4 (10%) in a random empty
        # cell; the chain never depends on where or what
        # spawns — the verify only requires exactly one new
        # 2-or-4 in an empty cell.
        for row in range(4):
            for col in range(4):
                if self.grid[row][col] == 0:
                    self.grid[row][col] = 2
                    return

    def _tiles(self):
        return [{"value": self.grid[r][c], "row": r + 1, "col": c + 1}
                for r in range(4) for c in range(4)
                if self.grid[r][c]]

    # -- the provider seams the driver calls ------------------

    def dom_read(self):
        self.reads += 1
        if (self.corrupt_from is not None
                and self.reads >= self.corrupt_from):
            # A broken DOM mid-session: one tile carries a value
            # no 2048 tile can have, so the whole tile set must
            # fail to parse, never half-read.
            tiles = self._tiles()
            tiles[0] = dict(tiles[0], value=3)
            return {"ok": True, "tiles": tiles, "score": self.score,
                    "over": False, "won": False}
        return {"ok": True, "tiles": self._tiles(),
                "score": self.score,
                "over": two048_board_status(self.grid) == "lost",
                "won": two048_board_status(self.grid) == "won"}

    def executor(self, tool, args):
        if tool != "browser_press":
            raise ValueError(
                f"simulated executor got tool {tool!r}, not "
                f"'browser_press' — the 2048 act is a key press")
        key = args.get("key")
        if key not in ARROW_KEYS:
            raise ValueError(
                f"simulated browser_press arrived with key {key!r}, "
                "not an arrow key")
        self.calls.append((tool, key))
        if self.block_first_act and len(self.calls) == 1:
            # Park the session thread inside the first act so
            # the test can say "stop playing 2048" mid-session
            # and then release it — the stop must halt the loop
            # with no further input sent.
            self.act_started.set()
            self.act_gate.wait(timeout=30)
        if len(self.calls) <= self.ignore_keys:
            # The page ignored the key: the board does not
            # change at all. The verify step must catch this —
            # the chain retries once, then halts, never claims
            # the move.
            return {"ok": True, "result": "done"}
        direction = {v: k for k, v in KEY_FOR_DIRECTION.items()}[key]
        new, merged, changed = two048_apply_move(self.grid, direction)
        if not changed:
            raise ValueError(
                f"simulated executor got a no-change key {key!r} — "
                "the decide step must never send one")
        self.grid = new
        self.score += merged
        self._spawn()
        return {"ok": True, "result": "done"}

    def providers(self):
        return {
            # The 2048 session must never grab the screen: the
            # DOM is the only reader. A capture call is a test
            # failure, not a fallback.
            "capture": self._forbidden_capture,
            "capture_block": lambda: None,
            "dom_read": self.dom_read,
            "find_window": lambda profile: {
                "ok": True, "rect": RECT, "pid": 1234,
                "title": "2048"},
            "active_title": lambda: "2048",
            "cursor_pos": lambda: (0, 0),
            "move_cursor": self._count_cursor_move,
            "integrity": self._count_integrity,
            "find_pid": self._count_pid_lookup,
            "fence": self._count_fence,
            "executor": self.executor,
            "available_tools": lambda: ["browser_press"],
            "clock": time.monotonic,
        }

    def _forbidden_capture(self, rect):
        self.captures += 1
        raise AssertionError(
            "the 2048 session grabbed the screen — the DOM is the "
            "only reader for this profile")

    def _count_cursor_move(self, x, y):
        self.cursor_moves += 1
        return {"ok": True}

    def _count_integrity(self, pid):
        self.integrity_checks += 1
        return {"blocked": False, "checked": True}

    def _count_pid_lookup(self, names):
        self.pid_lookups += 1
        return 1234

    def _count_fence(self, x, y, rect):
        self.fence_checks += 1
        return (True, {})


class _ProofSessionMixin:
    """One simulated session per test: the ledger goes to a tmp
    dir, the global session slot and the 2048 profile are
    restored afterwards, and a still-running thread is stopped
    rather than left behind for the next test."""

    def setUp(self):
        super().setUp()
        self._tmpdir = tempfile.mkdtemp(prefix="vyuk-proof-4-")
        self._real_session_dir = skills_games._session_dir
        tmp = Path(self._tmpdir)
        skills_games._session_dir = lambda: tmp
        self._real_state = skills_games._SESSION.get("state")
        self._real_summary = skills_games._SESSION.get("last_summary")
        profile = skills_games.GAME_PROFILES["2048-browser"]
        self._orig_profile = copy.deepcopy(profile)
        self.assertFalse(skills_games.game_session_active())

    def tearDown(self):
        try:
            if skills_games.game_session_active():
                skills_games.play_game("stop")
                self._wait_until_done(timeout=10)
        finally:
            with skills_games._SESSION_LOCK:
                skills_games._SESSION["state"] = self._real_state
                skills_games._SESSION["last_summary"] = self._real_summary
            skills_games._session_dir = self._real_session_dir
            profile = skills_games.GAME_PROFILES["2048-browser"]
            profile.clear()
            profile.update(copy.deepcopy(self._orig_profile))
            shutil.rmtree(self._tmpdir, ignore_errors=True)
        super().tearDown()

    def _wait_until_done(self, timeout=120):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not skills_games.game_session_active():
                return True
            time.sleep(0.02)
        return not skills_games.game_session_active()

    def _read_ledger(self):
        files = sorted(Path(self._tmpdir).glob("*.json"))
        self.assertEqual(len(files), 1,
                         f"expected exactly one session ledger, "
                         f"found {[f.name for f in files]}")
        return json.loads(files[0].read_text(encoding="utf-8"))

    def _start(self, sim, *, target_tile=TARGET_TILE):
        profile = skills_games.GAME_PROFILES["2048-browser"]
        profile["end_detection"] = dict(
            profile["end_detection"], win_tile=target_tile)
        return skills_games.start_game_session(
            "2048-browser", providers=sim.providers())


def _p95(values):
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = max(0, min(len(ordered) - 1,
                       int(0.95 * len(ordered))))
    return float(ordered[index])


class TestProof4FullGame(_ProofSessionMixin, unittest.TestCase):
    def test_full_game_to_512_by_voice_alone_shape(self):
        # The voice command, exactly as spoken: "play 2048"
        # parses to the start action for the 2048 profile, and
        # the session is started through the thin play_game tool
        # — the same path the voice loop calls. No mouse,
        # keyboard, or help touches the simulated game at any
        # point: the only input is the chain's own executor.
        parsed = skills_games.matches_game_play_command("play 2048")
        self.assertEqual(parsed, {"action": "start",
                                  "game": "2048-browser",
                                  "reason": ""})
        sim = Simulated2048()
        line = self._start(sim)
        self.assertIn("Starting 2048 (in the browser)", line)
        self.assertTrue(self._wait_until_done(timeout=120),
                        "the simulated game did not finish in 120 s")
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "won", ledger)
        # The pure-solver count, pinned: the deterministic sim
        # (first-empty spawn, always 2) plus the deterministic
        # greedy (merged, corner, snake, empties; up, left,
        # down, right) reaches 512 in this many verified moves.
        self.assertEqual(ledger["moves_played"], 380, ledger)
        self.assertEqual(len(ledger["moves"]), 380)
        self.assertTrue(all(m["verified"] for m in ledger["moves"]))
        # Every move is an arrow key through browser_press, with
        # its direction recorded — no mouse tool anywhere.
        self.assertEqual(len(sim.calls), 380)
        for (tool, key), move in zip(sim.calls, ledger["moves"]):
            self.assertEqual(tool, "browser_press")
            self.assertIn(key, ARROW_KEYS)
            self.assertEqual(move["key"], key)
            self.assertEqual(KEY_FOR_DIRECTION[move["direction"]],
                             key)
        # The transcript is the per-step evidence: observe →
        # decide → act → verify for every turn, all verified.
        kinds = [e["kind"] for e in ledger["transcript"]]
        self.assertEqual(len(kinds), 380 * 4)
        for turn in range(380):
            self.assertEqual(kinds[turn * 4:(turn + 1) * 4],
                             ["read", "decide", "tool", "read"])
        self.assertTrue(all(e["verified"]
                            for e in ledger["transcript"]))
        # Never a pixel, never a cursor, never a UIPI check:
        # the DOM is the only reader and browser_press the only
        # act for this profile.
        self.assertEqual(sim.captures, 0)
        self.assertEqual(sim.cursor_moves, 0)
        self.assertEqual(sim.integrity_checks, 0)
        self.assertEqual(sim.pid_lookups, 0)
        self.assertEqual(sim.fence_checks, 0)
        # No pixels anywhere in the ledger: moves, timings,
        # transcript only.
        ledger_text = json.dumps(ledger)
        self.assertNotIn("frame", ledger_text)
        self.assertNotIn("pixels", ledger_text)
        self.assertNotIn("base64", ledger_text)

    def test_full_game_timings_meet_the_budget(self):
        sim = Simulated2048()
        self._start(sim)
        self.assertTrue(self._wait_until_done(timeout=120))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "won", ledger)
        timings = ledger["timings"]
        self.assertEqual(len(timings), 380)
        for entry in timings:
            for key in ("capture_ms", "parse_ms", "decide_ms",
                        "act_ms", "verify_ms", "total_ms"):
                self.assertIn(key, entry)
                self.assertGreaterEqual(entry[key], 0.0)
        totals = [t["total_ms"] for t in timings]
        p50 = statistics.median(totals)
        p95 = _p95(totals)
        # §4e budget: <= 1,000 ms/move (p95), broken out per
        # stage — the same shape as Minesweeper, because the
        # loop is identical (DOM read replaces pixel parse).
        # Headless numbers are the floor, not the field check
        # — the real PC's p95 is still owed — but the chain
        # must already be inside the budget here.
        self.assertLessEqual(p95, 1000.0,
                             f"p95 {p95:.1f} ms over the 1,000 ms "
                             f"budget (p50 {p50:.1f} ms)")
        self.assertLessEqual(
            _p95([t["capture_ms"] for t in timings]), 400.0)
        self.assertLessEqual(
            _p95([t["parse_ms"] for t in timings]), 300.0)
        self.assertLessEqual(
            _p95([t["decide_ms"] for t in timings]), 100.0)
        self.assertLessEqual(
            _p95([t["act_ms"] for t in timings]), 100.0)
        self.assertLessEqual(
            _p95([t["verify_ms"] for t in timings]), 300.0)
        print(f"\n[Proof 4 headless] won to 512 in {len(timings)} "
              f"moves: total p50 {p50:.1f} ms, p95 {p95:.1f} ms "
              f"(budget 1,000 ms); slowest move "
              f"{max(totals):.1f} ms")


class TestProof4Halts(_ProofSessionMixin, unittest.TestCase):
    def test_no_change_key_is_caught_and_retried(self):
        # The page ignores the first key press: the board does
        # not change, so the verify step must catch "nothing
        # changed" — the chain retries the move once, the key
        # lands on the second try, and the move is verified
        # exactly once. One extra key sent, zero moves claimed
        # unverified.
        sim = Simulated2048(ignore_keys=1)
        self._start(sim)
        self.assertTrue(self._wait_until_done(timeout=120))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "won", ledger)
        self.assertEqual(ledger["moves_played"], 380, ledger)
        self.assertEqual(len(sim.calls), 381)
        self.assertTrue(all(m["verified"] for m in ledger["moves"]))

    def test_ignored_keys_halt_without_a_claim(self):
        # The page ignores every key: the first press changes
        # nothing, the retry changes nothing, and the chain
        # halts having claimed no move at all — exactly two
        # keys sent, zero verified moves.
        sim = Simulated2048(ignore_keys=10000)
        self._start(sim)
        self.assertTrue(self._wait_until_done(timeout=120))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "halted", ledger)
        self.assertEqual(ledger["moves_played"], 0, ledger)
        self.assertEqual(len(sim.calls), 2)
        self.assertIn("did not change", ledger["halt_reason"] or "")

    def test_stop_word_mid_session_halts_the_loop(self):
        # The voice stop path: "stop playing 2048" parses to
        # the stop action, and play_game("stop") is what the
        # voice loop calls.
        self.assertEqual(
            skills_games.matches_game_play_command("stop playing 2048"),
            {"action": "stop", "game": "2048-browser", "reason": ""})
        sim = Simulated2048(block_first_act=True)
        self._start(sim)
        self.assertTrue(sim.act_started.wait(timeout=10),
                        "the session never reached its first act")
        self.assertTrue(skills_games.game_session_active())
        line = skills_games.play_game("stop")
        self.assertIn("Stopping 2048 (in the browser)", line)
        sim.act_gate.set()
        self.assertTrue(self._wait_until_done(timeout=10))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "halted", ledger)
        self.assertIn("stopped by the user",
                      ledger["halt_reason"] or "")
        # No further input was sent after the stop: exactly
        # the one in-flight key, and the in-flight move was
        # never counted as verified — the chain halted before
        # its verify step, so it claims nothing it did not
        # re-read.
        self.assertEqual(len(sim.calls), 1)
        self.assertEqual(ledger["moves_played"], 0, ledger)

    def test_unreadable_dom_mid_session_halts(self):
        # The DOM reads clean for the first turn, then one tile
        # carries an impossible value (a broken page / a
        # misread): the chain halts at the next observe, with
        # the one verified move banked and no further key sent.
        sim = Simulated2048(corrupt_from=4)
        self._start(sim)
        self.assertTrue(self._wait_until_done(timeout=120))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "halted", ledger)
        self.assertEqual(ledger["moves_played"], 1, ledger)
        self.assertEqual(len(sim.calls), 1)
        self.assertIn("board_ok", ledger["halt_reason"] or "")
        reads = [e for e in ledger["transcript"]
                 if e["kind"] == "read"]
        self.assertTrue(reads)
        self.assertFalse(reads[-1]["verified"])
        self.assertIn("board_ok", reads[-1]["reason"])

    def test_dom_read_failure_names_the_bad_tile(self):
        # The parse reason itself — the tile with the
        # impossible value — is what the observe read returns,
        # so the halt names the tile, not just the field.
        sim = Simulated2048(corrupt_from=1)
        providers = sim.providers()
        state = skills_games._new_chain_state(
            skills_games.GAME_PROFILES["2048-browser"],
            {"ok": True, "rect": RECT, "pid": 1234,
             "title": "2048"}, "read-test-2048")
        state["board_rect"] = RECT
        result = skills_games._read_observe_2048(
            {}, state=state, providers=providers)
        self.assertFalse(result["ok"])
        self.assertIn("value 3", result["reason"])

    def test_no_legal_move_ends_the_game_as_a_loss(self):
        # A board with no move that changes anything is the
        # game being over — the session ends "lost", a
        # completion, not a halt-and-ask: there is nothing to
        # ask in 2048, every legal move is safe.
        profile = skills_games.GAME_PROFILES["2048-browser"]
        profile["end_detection"] = dict(
            profile["end_detection"], win_tile=4096)
        sim = Simulated2048()
        # Fill the grid with a full, unmergeable board by
        # driving the sim directly: the decide step must see
        # no legal move on the first observe.
        sim.grid = [[2, 4, 2, 4], [4, 2, 4, 2],
                    [2, 4, 2, 4], [4, 2, 4, 2]]
        line = skills_games.start_game_session(
            "2048-browser", providers=sim.providers())
        self.assertIn("Starting 2048 (in the browser)", line)
        self.assertTrue(self._wait_until_done(timeout=120))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "lost", ledger)
        self.assertEqual(ledger["moves_played"], 0, ledger)
        self.assertEqual(len(sim.calls), 0)


class TestProof4Caps(_ProofSessionMixin, unittest.TestCase):
    def test_move_cap_trips_honestly(self):
        profile = skills_games.GAME_PROFILES["2048-browser"]
        profile["caps"] = {"max_moves": 3, "max_minutes": 60,
                           "max_sessions": 1}
        sim = Simulated2048()
        self._start(sim)
        self.assertTrue(self._wait_until_done(timeout=120))
        ledger = self._read_ledger()
        # A cap is an ending with a summary, not an error:
        # exactly 3 verified moves, then the session ends.
        self.assertEqual(ledger["outcome"], "ended", ledger)
        self.assertEqual(ledger["moves_played"], 3, ledger)
        self.assertEqual(len(sim.calls), 3)
        self.assertIn("move cap reached (3 moves)",
                      ledger["halt_reason"] or "")

    def test_time_cap_gate_ends_the_session(self):
        # The time cap cannot wait 60 minutes in a test, so
        # it is pinned at the gate: a session started long
        # ago ends on the cap before any step is built.
        profile = skills_games.GAME_PROFILES["2048-browser"]
        sim = Simulated2048()
        state = skills_games._new_chain_state(
            profile, {"ok": True, "rect": RECT, "pid": 1234,
                      "title": "2048"}, "cap-test-2048")
        state["started_at_monotonic"] = time.monotonic() - 4000
        kind, reason = skills_games._pre_turn_gate(
            state, sim.providers(), profile)
        self.assertEqual(kind, "end")
        self.assertIn("time cap reached (60 minutes)", reason)


class TestTwo048Rules(unittest.TestCase):
    """The merge rules, pinned by hand-computed cases: the one
    definition the simulated game enacts and the driver's
    verify predicts with. If this definition were wrong, the
    real game — not the chain — would catch it at the field
    check, so these cases are the proof the definition is the
    real 2048 rule."""

    def test_slide_left_merges_each_pair_once(self):
        new, merged, changed = two048_apply_move(
            [[2, 2, 4, 4], [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]],
            "left")
        self.assertEqual(new[0], [4, 8, 0, 0])
        self.assertEqual(merged, 12)
        self.assertTrue(changed)

    def test_no_double_merge_in_one_move(self):
        # [2,2,2,2] merges into [4,4], not [8]: a tile created
        # by a merge cannot merge again in the same move.
        new, merged, changed = two048_apply_move(
            [[2, 2, 2, 2], [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]],
            "left")
        self.assertEqual(new[0], [4, 4, 0, 0])
        self.assertEqual(merged, 8)
        self.assertTrue(changed)

    def test_slide_right_and_up_and_down(self):
        grid = [[2, 0, 2, 0], [4, 0, 0, 4], [0, 0, 0, 0],
                [0, 0, 0, 0]]
        new, merged, _ = two048_apply_move(grid, "right")
        self.assertEqual(new[0], [0, 0, 0, 4])
        self.assertEqual(new[1], [0, 0, 0, 8])
        self.assertEqual(merged, 12)
        new, merged, _ = two048_apply_move(grid, "up")
        self.assertEqual([new[r][0] for r in range(4)],
                         [2, 4, 0, 0])
        self.assertEqual([new[r][2] for r in range(4)],
                         [2, 0, 0, 0])
        self.assertEqual(merged, 0)
        new, merged, _ = two048_apply_move(grid, "down")
        self.assertEqual([new[r][0] for r in range(4)],
                         [0, 0, 2, 4])
        self.assertEqual(merged, 0)

    def test_no_change_move_reports_unchanged(self):
        _, _, changed = two048_apply_move(
            [[2, 4, 8, 16], [32, 64, 128, 256], [2, 4, 8, 16],
             [32, 64, 128, 256]],
            "left")
        self.assertFalse(changed)

    def test_unknown_direction_raises(self):
        with self.assertRaises(ValueError):
            two048_apply_move([[0] * 4 for _ in range(4)], "diagonal")


class TestTwo048Solver(unittest.TestCase):
    """The greedy decide step: maximise merged value, keep the
    largest tile in a corner, then the snake gradient, then
    empty cells; None when no move changes the board."""

    def test_picks_the_highest_merge(self):
        # Left merges 4+4=8, up merges 2+2=4: left wins.
        grid = [[4, 4, 0, 0], [2, 0, 0, 0], [2, 0, 0, 0],
                [0, 0, 0, 0]]
        move = two048_best_move(grid)
        self.assertEqual(move["direction"], "left")
        self.assertEqual(move["key"], "ArrowLeft")
        self.assertEqual(move["merged"], 8)

    def test_returns_none_when_no_move_changes_the_board(self):
        grid = [[2, 4, 2, 4], [4, 2, 4, 2],
                [2, 4, 2, 4], [4, 2, 4, 2]]
        self.assertIsNone(two048_best_move(grid))

    def test_status_won_lost_playing(self):
        self.assertEqual(two048_board_status(
            [[2048, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0],
             [0, 0, 0, 0]]), "won")
        self.assertEqual(two048_board_status(
            [[2, 4, 2, 4], [4, 2, 4, 2],
             [2, 4, 2, 4], [4, 2, 4, 2]]), "lost")
        self.assertEqual(two048_board_status(
            [[2, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0],
             [0, 0, 0, 0]]), "playing")

    def test_parse_tiles_valid_set(self):
        parsed = two048_parse_tiles(
            [{"value": 2, "row": 1, "col": 1},
             {"value": 4, "row": 4, "col": 4}])
        self.assertTrue(parsed["ok"], parsed)
        self.assertEqual(parsed["board"][0][0], 2)
        self.assertEqual(parsed["board"][3][3], 4)
        self.assertEqual(parsed["board"][1][1], 0)

    def test_parse_tiles_refuses_impossible_values(self):
        self.assertFalse(two048_parse_tiles(
            [{"value": 3, "row": 1, "col": 1}])["ok"])
        self.assertFalse(two048_parse_tiles(
            [{"value": 1, "row": 1, "col": 1}])["ok"])

    def test_parse_tiles_refuses_bad_positions_and_duplicates(self):
        self.assertFalse(two048_parse_tiles(
            [{"value": 2, "row": 5, "col": 1}])["ok"])
        self.assertFalse(two048_parse_tiles(
            [{"value": 2, "row": 1, "col": 1},
             {"value": 4, "row": 1, "col": 1}])["ok"])

    def test_parse_tiles_refuses_empty_and_overfull_sets(self):
        self.assertFalse(two048_parse_tiles([])["ok"])
        tiles = [{"value": 2, "row": r + 1, "col": c + 1}
                 for r in range(4) for c in range(4)]
        tiles.append({"value": 2, "row": 1, "col": 1})
        self.assertFalse(two048_parse_tiles(tiles)["ok"])


class TestTwo048Verify(unittest.TestCase):
    """``_verify_2048_move`` at the unit level: the predicted
    change is the merge rule plus exactly one new 2-or-4 in an
    empty cell — anything else is unverified."""

    def _state_for(self, direction):
        profile = skills_games.GAME_PROFILES["2048-browser"]
        state = skills_games._new_chain_state(
            profile, {"ok": True, "rect": RECT, "pid": 1234,
                      "title": "2048"}, "verify-test-2048")
        state["last_move"] = {
            "action": "move", "direction": direction,
            "key": KEY_FOR_DIRECTION[direction],
            "predicted": {"from": None, "to": "merged + one new tile"},
        }
        return state

    def test_merge_plus_one_spawn_verifies(self):
        before = [[2, 2, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0],
                  [0, 0, 0, 0]]
        after = [[4, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0],
                 [0, 0, 0, 2]]
        state = self._state_for("left")
        ok, reason = skills_games._verify_2048_move(state, before, after)
        self.assertTrue(ok, reason)

    def test_no_change_fails(self):
        before = [[2, 4, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0],
                  [0, 0, 0, 0]]
        state = self._state_for("left")
        ok, reason = skills_games._verify_2048_move(
            state, before, [list(line) for line in before])
        self.assertFalse(ok)
        self.assertIn("did not change", reason)

    def test_spawn_of_8_fails(self):
        before = [[2, 2, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0],
                  [0, 0, 0, 0]]
        after = [[4, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0],
                 [0, 0, 0, 8]]
        state = self._state_for("left")
        ok, reason = skills_games._verify_2048_move(state, before, after)
        self.assertFalse(ok)
        self.assertIn("not a 2 or a 4", reason)

    def test_two_spawns_fail(self):
        before = [[2, 2, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0],
                  [0, 0, 0, 0]]
        after = [[4, 2, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0],
                 [0, 0, 0, 2]]
        state = self._state_for("left")
        ok, reason = skills_games._verify_2048_move(state, before, after)
        self.assertFalse(ok)
        self.assertIn("exactly one", reason)

    def test_unpredicted_change_fails(self):
        before = [[2, 2, 4, 0], [0, 0, 0, 0], [0, 0, 0, 0],
                  [0, 0, 0, 0]]
        # The merge says [4,4,0,0]; the 4 that the merge placed
        # became an 8 instead — that is not the merge rule and
        # not a spawn, so the move is unverified.
        after = [[4, 8, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0],
                 [0, 0, 0, 2]]
        state = self._state_for("left")
        ok, reason = skills_games._verify_2048_move(state, before, after)
        self.assertFalse(ok)
        self.assertIn("didn't predict", reason)


class TestProof4ProfileAndRouting(unittest.TestCase):
    def test_both_profiles_validate(self):
        problems = skills_games.validate_game_profiles()
        self.assertEqual(problems, {"minesweeper-classic": [],
                                    "2048-browser": [],
                                    "solitaire-klondike": []})

    def test_play_2048_command_shapes(self):
        self.assertEqual(
            skills_games.matches_game_play_command("play 2048"),
            {"action": "start", "game": "2048-browser", "reason": ""})
        self.assertEqual(
            skills_games.matches_game_play_command(
                "play a game of 2048"),
            {"action": "start", "game": "2048-browser", "reason": ""})
        self.assertEqual(
            skills_games.matches_game_play_command(
                "play 2048 in the browser"),
            {"action": "start", "game": "2048-browser", "reason": ""})
        # 2048 is no longer a refused name.
        self.assertEqual(
            skills_games.matches_game_play_command("play chess")
            ["action"], "refuse")

    def test_play_2048_ranks_above_play_music(self):
        ranked = rank_tools_keyword(registry, "play 2048")
        # The game-vs-music negative pair (ROUTE-01, widened
        # in Proof 4) pushes play_music out of the ranking for
        # a game query, so play_game leads outright.
        self.assertEqual(ranked[0], "play_game")
        self.assertNotIn("play_music", ranked)

    def test_play_music_still_ranks_first_for_music(self):
        ranked = rank_tools_keyword(registry, "play music")
        self.assertIn("play_music", ranked)
        self.assertLess(ranked.index("play_music"),
                        ranked.index("play_game")
                        if "play_game" in ranked else 99)


if __name__ == "__main__":
    unittest.main()
