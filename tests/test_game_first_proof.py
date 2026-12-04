"""Phase 9c — FIRST PROOF: play Minesweeper by voice alone,
headless end-to-end (plan §6).

The LIVE proof can only happen on the user's real Windows PC
with real Microsoft Minesweeper installed, which this Linux
lab does not have. So this file proves the composition
end-to-end against a SIMULATED Minesweeper board — and says
so in every test name and docstring. What is simulated: the
screen (a fake grab returns synthetic frames painted from a
simulated board, with the driver's own profile colour map)
and the clicks (a fake executor mutates the simulated board
exactly as the real game would: left-click reveals, with the
real zero-flood rule; right-click flags). What is REAL: every
line of 9a/9b code in between — ``read_cell_grid`` /
``calibrate_grid`` parsing the frames, ``minesweeper_safe_move``
deciding, ``live_chain`` running observe → decide → act →
verify, the session driver, the caps, the stop flag, the
ledger. A test that passes here proves the chain composes;
it does NOT prove the real Store board reads, the real mouse
lands, or the voice path hears — those are the field check
(§7), still owed.

- full game: a solvable synthetic board (10 mines, scattered
  so the first click does NOT flood the whole board) is won
  by the chain alone, move by move, with per-stage timings
  recorded and the p95 checked against the §4e budget
  (<= 1,000 ms/move).
- 50/50 board: the chain halts and asks instead of guessing.
- stop word mid-session: no further input is sent after
  "stop playing".
- unreadable board mid-session: a cell going to an unknown
  colour halts the chain.
- caps: the move cap ends the session honestly; the time-cap
  gate is pinned at the gate level.
- zero-flood: a 0-click that opens a whole region verifies —
  the predicted change is the clicked cell plus its flood
  closure, not one cell (the 9c integration fix, §12).
"""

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

import numpy as np  # noqa: E402

from core import skills_games  # noqa: E402

CELL = 32
ROWS = COLS = 9
RECT = (0, 0, 288, 288)

#: The driver's own profile colour map — the simulated board
#: is painted in exactly the colours the chain reads, so a
#: misread here would be the chain's own map failing, not a
#: test-colour mismatch. (The 9a tests use their own separable
#: TEST_COLOURS; the sim must use the profile's.)
_PROFILE_MAP = skills_games.GAME_PROFILES[
    "minesweeper-classic"]["read"]["colour_map"]

_FACE_OF = {
    "covered": "covered",
    "flagged": "covered",
    "mine-hit": "mine-hit",
}
for _n in range(9):
    _FACE_OF[f"revealed {_n}"] = "revealed 0"


def _sim_frame(values, cell=CELL):
    """Paint a board of cell values as an RGB frame in profile
    colours — same shape as the 9a ``make_frame`` builder (face
    colour per cell, 9x9 glyph block at the centre for numbers,
    flags, and the mine glyph), so the reader sees exactly what
    it would see on a real board painted in these colours."""
    frame = np.zeros((ROWS * cell, COLS * cell, 3), dtype=np.uint8)
    for r in range(ROWS):
        for c in range(COLS):
            value = values[r][c]
            face = _PROFILE_MAP[_FACE_OF[value]][0]
            x0, y0 = c * cell, r * cell
            frame[y0:y0 + cell, x0:x0 + cell] = face
            glyph = None
            if value == "flagged" or value.startswith("revealed "):
                if value != "revealed 0":
                    glyph = _PROFILE_MAP[value][0]
            elif value == "mine-hit":
                glyph = (0, 0, 0)
            if glyph is not None:
                g0 = cell // 2 - 4
                frame[y0 + g0:y0 + g0 + 9,
                      x0 + g0:x0 + g0 + 9] = glyph
    return frame


def _neighbours(row, col):
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if dr == 0 and dc == 0:
                continue
            nr, nc = row + dr, col + dc
            if 0 <= nr < ROWS and 0 <= nc < COLS:
                yield nr, nc


#: A solvable synthetic board (found by search over random
#: 10-mine layouts against the real solver): the first click
#: does not flood the whole board, the solver flags all 10
#: mines and wins in 40 verified moves. Deterministic — the
#: solver and the sim are both deterministic, so the move
#: count is pinned, not approximate.
WIN_MINES = frozenset([
    (0, 2), (1, 5), (1, 7), (2, 4), (2, 5),
    (4, 1), (4, 2), (4, 7), (6, 7), (7, 2),
])

#: A 50/50 board: two mines flank the centre cell, so the
#: first click reveals a 2 with eight covered neighbours and
#: no provably-safe move anywhere.
FIFTY_FIFTY_MINES = frozenset([
    (4, 3), (4, 5), (0, 0), (0, 8), (8, 0), (8, 8),
    (0, 4), (8, 4), (2, 2), (6, 6),
])


class SimulatedMinesweeper:
    """A Minesweeper game as the chain's fake world: the board
    state, the frame painter, and the click receiver.

    ``capture`` paints the current board; ``executor`` applies
    a click to the board the way the real game would (reveal
    with zero-flood, flag). The cursor is simulated too: it
    sits where the chain last put it, so the driver's
    cursor-takeover check sees a chain-owned cursor, exactly
    as on a real PC where SendInput moves the real cursor.
    """

    def __init__(self, mines, *, corrupt_from=None,
                 block_first_act=False):
        self.mines = set(mines)
        self.revealed = {}  # (row, col) -> int number, or "mine"
        self.flagged = set()
        self.cursor = (0, 0)
        self.captures = 0
        self.calls = []  # (tool, x, y) — every click the chain sent
        self.violations = []
        self.corrupt_from = corrupt_from
        self.block_first_act = block_first_act
        self.act_started = threading.Event()
        self.act_gate = threading.Event()

    def _mine_count(self, row, col):
        return sum((nr, nc) in self.mines
                   for nr, nc in _neighbours(row, col))

    def values_board(self):
        board = []
        for r in range(ROWS):
            line = []
            for c in range(COLS):
                if (r, c) in self.flagged:
                    line.append("flagged")
                elif (r, c) in self.revealed:
                    value = self.revealed[(r, c)]
                    line.append("mine-hit" if value == "mine"
                                else f"revealed {value}")
                else:
                    line.append("covered")
            board.append(line)
        return board

    def reveal(self, row, col):
        """Left-click a cell, with the real zero-flood rule: a
        0 opens its whole connected blank region plus the
        bordering numbers. A mine is a loss, recorded, never
        hidden."""
        if (row, col) in self.mines:
            self.revealed[(row, col)] = "mine"
            return
        number = self._mine_count(row, col)
        self.revealed[(row, col)] = number
        if number != 0:
            return
        stack = [(row, col)]
        seen = {(row, col)}
        while stack:
            cr, cc = stack.pop()
            for nr, nc in _neighbours(cr, cc):
                if ((nr, nc) in seen or (nr, nc) in self.flagged
                        or (nr, nc) in self.mines):
                    continue
                seen.add((nr, nc))
                value = self._mine_count(nr, nc)
                self.revealed[(nr, nc)] = value
                if value == 0:
                    stack.append((nr, nc))

    def flag(self, row, col):
        self.flagged.add((row, col))

    # -- the provider seams the driver calls ------------------

    def capture(self, rect):
        self.captures += 1
        frame = _sim_frame(self.values_board())
        if (self.corrupt_from is not None
                and self.captures >= self.corrupt_from):
            # A pop-up / redraw failure mid-session: one cell
            # goes to a colour no value in the map owns, so the
            # whole board must fail to parse, never half-read.
            frame[0:CELL, 0:CELL] = (200, 30, 200)
        return {"ok": True, "frame": frame, "timestamp": 0.0,
                "monitor": 0, "region": tuple(rect),
                "source": "simulated-board", "backend": "test"}

    def executor(self, tool, args):
        if tool == "click_anywhere":
            x, y = (int(v) for v in
                    str(args.get("target", "")).split(","))
            if args.get("confirm") is not True:
                raise ValueError(
                    "simulated click arrived without confirm=true")
        elif tool == "mouse_control":
            if args.get("action") != "right_click":
                raise ValueError(
                    f"simulated mouse_control arrived with "
                    f"action {args.get('action')!r}, not right_click")
            x, y = int(args["x"]), int(args["y"])
        else:
            raise ValueError(
                f"simulated executor got unknown tool {tool!r}")
        if not (0 <= x < RECT[2] and 0 <= y < RECT[3]):
            raise ValueError(
                f"simulated click at {(x, y)} is outside the board "
                f"rect {RECT} — the fence should have refused it")
        self.calls.append((tool, x, y))
        self.cursor = (x, y)
        row, col = y // CELL, x // CELL
        if self.block_first_act and len(self.calls) == 1:
            # Park the session thread inside the first act so
            # the test can say "stop playing" mid-session and
            # then release it — the stop must halt the loop
            # with no further input sent.
            self.act_started.set()
            self.act_gate.wait(timeout=30)
        if (row, col) in self.revealed:
            raise ValueError(
                f"simulated click on already-revealed cell "
                f"(row {row + 1}, column {col + 1})")
        if (row, col) in self.flagged and tool == "click_anywhere":
            raise ValueError(
                f"simulated reveal on flagged cell "
                f"(row {row + 1}, column {col + 1})")
        if tool == "click_anywhere":
            self.reveal(row, col)
        else:
            self.flag(row, col)
        return {"ok": True, "result": "done"}

    def providers(self):
        return {
            "capture": self.capture,
            "capture_block": lambda: None,
            "find_window": lambda profile: {
                "ok": True, "rect": RECT, "pid": 1234,
                "title": "Minesweeper"},
            "active_title": lambda: "Minesweeper",
            "cursor_pos": lambda: self.cursor,
            "move_cursor": lambda x, y: self._move_cursor(x, y),
            "integrity": lambda pid: {"blocked": False,
                                      "checked": True},
            "find_pid": lambda names: 1234,
            "fence": lambda x, y, rect: (True, {}),
            "executor": self.executor,
            "available_tools": lambda: ["click_anywhere",
                                        "mouse_control"],
            "clock": time.monotonic,
        }

    def _move_cursor(self, x, y):
        self.cursor = (int(x), int(y))
        return {"ok": True}


class _ProofSessionMixin:
    """One simulated session per test: the ledger goes to a
    tmp dir, the global session slot and the profile caps are
    restored afterwards, and a still-running thread is stopped
    rather than left behind for the next test."""

    def setUp(self):
        super().setUp()
        self._tmpdir = tempfile.mkdtemp(prefix="vyuk-proof-9c-")
        self._real_session_dir = skills_games._session_dir
        tmp = Path(self._tmpdir)
        skills_games._session_dir = lambda: tmp
        self._real_state = skills_games._SESSION.get("state")
        self._real_summary = skills_games._SESSION.get("last_summary")
        profile = skills_games.GAME_PROFILES["minesweeper-classic"]
        self._orig_caps = dict(profile["caps"])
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
            profile = skills_games.GAME_PROFILES["minesweeper-classic"]
            profile["caps"] = self._orig_caps
            shutil.rmtree(self._tmpdir, ignore_errors=True)
        super().tearDown()

    def _wait_until_done(self, timeout=60):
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


def _p95(values):
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = max(0, min(len(ordered) - 1,
                       int(0.95 * len(ordered))))
    return float(ordered[index])


class TestFirstProofFullGame(_ProofSessionMixin, unittest.TestCase):
    def test_full_game_won_by_voice_alone_shape(self):
        # The voice command, exactly as spoken: "play
        # Minesweeper" parses to the start action, and the
        # session is started through the thin play_game tool —
        # the same path the voice loop calls. No mouse,
        # keyboard, or help touches the simulated game at any
        # point: the only input is the chain's own executor.
        parsed = skills_games.matches_game_play_command(
            "play Minesweeper")
        self.assertEqual(parsed, {"action": "start",
                                  "game": "minesweeper-classic",
                                  "reason": ""})
        sim = SimulatedMinesweeper(WIN_MINES)
        # start_game_session takes the injectable providers;
        # play_game("start") would use the real Windows seams,
        # so the proof starts the driver directly with the
        # simulated providers, through the same start entry
        # the tool calls.
        line = skills_games.start_game_session(
            "minesweeper-classic", providers=sim.providers())
        self.assertIn("Starting Microsoft Minesweeper (Classic)",
                      line)
        self.assertTrue(self._wait_until_done(timeout=60),
                        "the simulated game did not finish in 60 s")
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "won", ledger)
        # The pure-solver count, pinned: 40 verified moves
        # (30 reveals + 10 flags), every one verified by a
        # re-observe, none guessed, none claimed unverified.
        self.assertEqual(ledger["moves_played"], 40, ledger)
        self.assertEqual(len(ledger["moves"]), 40)
        self.assertTrue(all(m["verified"] for m in ledger["moves"]))
        flags = [m for m in ledger["moves"]
                 if m["action"] == "flag"]
        reveals = [m for m in ledger["moves"]
                   if m["action"] == "reveal"]
        self.assertEqual(len(flags), 10)
        self.assertEqual(len(reveals), 30)
        # Every flagged cell is a real mine; every revealed
        # cell is a real safe cell — the chain never flagged
        # a safe cell and never revealed a mine.
        for move in flags:
            self.assertIn((move["row"], move["col"]), WIN_MINES)
        for move in reveals:
            self.assertNotIn((move["row"], move["col"]), WIN_MINES)
        # The transcript is the per-step evidence: observe →
        # decide → act → verify for every turn, all verified.
        kinds = [e["kind"] for e in ledger["transcript"]]
        self.assertEqual(len(kinds), 40 * 4)
        for turn in range(40):
            self.assertEqual(kinds[turn * 4:(turn + 1) * 4],
                             ["read", "decide", "tool", "read"])
        self.assertTrue(all(e["verified"]
                            for e in ledger["transcript"]))
        # Every click the chain sent stayed inside the board
        # rect, at a cell centre, through the right tool:
        # click_anywhere (confirm=true) for reveals,
        # mouse_control right_click for flags.
        self.assertEqual(len(sim.calls), 40)
        for (tool, x, y), move in zip(sim.calls, ledger["moves"]):
            self.assertEqual((y // CELL, x // CELL),
                             (move["row"], move["col"]))
            self.assertEqual((x % CELL, y % CELL), (16, 16))
            if move["action"] == "flag":
                self.assertEqual(tool, "mouse_control")
            else:
                self.assertEqual(tool, "click_anywhere")
        # No pixels anywhere in the ledger: moves, timings,
        # transcript only.
        ledger_text = json.dumps(ledger)
        self.assertNotIn("frame", ledger_text)
        self.assertNotIn("pixels", ledger_text)
        self.assertNotIn("base64", ledger_text)

    def test_full_game_timings_meet_the_budget(self):
        sim = SimulatedMinesweeper(WIN_MINES)
        skills_games.start_game_session(
            "minesweeper-classic", providers=sim.providers())
        self.assertTrue(self._wait_until_done(timeout=60))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "won", ledger)
        timings = ledger["timings"]
        self.assertEqual(len(timings), 40)
        for entry in timings:
            for key in ("capture_ms", "parse_ms", "decide_ms",
                        "act_ms", "verify_ms", "total_ms"):
                self.assertIn(key, entry)
                self.assertGreaterEqual(entry[key], 0.0)
        totals = [t["total_ms"] for t in timings]
        p50 = statistics.median(totals)
        p95 = _p95(totals)
        # §4e budget: <= 1,000 ms/move (p95), broken out per
        # stage. Headless numbers are the floor, not the
        # field check — the real PC's p95 is still owed — but
        # the chain must already be inside the budget here,
        # and the per-stage split must be recorded, not a
        # single lumped number.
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
        # The proof-run record, in the test output as well as
        # the ledger: honest headless numbers, labelled as
        # headless — never presented as the Windows numbers.
        print(f"\n[9c headless proof] won in {len(timings)} moves: "
              f"total p50 {p50:.1f} ms, p95 {p95:.1f} ms "
              f"(budget 1,000 ms); slowest move "
              f"{max(totals):.1f} ms")


class TestFirstProofHalts(_ProofSessionMixin, unittest.TestCase):
    def test_fifty_fifty_board_halts_and_asks(self):
        sim = SimulatedMinesweeper(FIFTY_FIFTY_MINES)
        skills_games.start_game_session(
            "minesweeper-classic", providers=sim.providers())
        self.assertTrue(self._wait_until_done(timeout=60))
        ledger = self._read_ledger()
        # One verified move (the centre reveal), then the
        # chain halts and asks — it never guesses a 50/50.
        self.assertEqual(ledger["outcome"], "halted", ledger)
        self.assertEqual(ledger["moves_played"], 1, ledger)
        self.assertEqual(len(sim.calls), 1)
        reason = ledger["halt_reason"] or ""
        self.assertIn("can't tell", reason)
        self.assertIn("row 4, column 5", reason)
        self.assertIn("never guess", reason.lower())
        # The halt names the ambiguous cells in words, and the
        # transcript shows the decide step refusing, not a
        # failed click.
        decides = [e for e in ledger["transcript"]
                   if e["kind"] == "decide"]
        self.assertTrue(decides)
        self.assertIn("can't tell", decides[-1]["detail"])

    def test_stop_word_mid_session_halts_the_loop(self):
        # The voice stop path: "stop playing" parses to the
        # stop action, and play_game("stop") is what the
        # voice loop calls.
        self.assertEqual(
            skills_games.matches_game_play_command("stop playing"),
            {"action": "stop", "game": "minesweeper-classic",
             "reason": ""})
        sim = SimulatedMinesweeper(WIN_MINES, block_first_act=True)
        skills_games.start_game_session(
            "minesweeper-classic", providers=sim.providers())
        self.assertTrue(sim.act_started.wait(timeout=10),
                        "the session never reached its first act")
        self.assertTrue(skills_games.game_session_active())
        line = skills_games.play_game("stop")
        self.assertIn("Stopping Microsoft Minesweeper (Classic)",
                      line)
        sim.act_gate.set()
        self.assertTrue(self._wait_until_done(timeout=10))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "halted", ledger)
        self.assertIn("stopped by the user",
                      ledger["halt_reason"] or "")
        # No further input was sent after the stop: exactly
        # the one in-flight click, and the in-flight move was
        # never counted as verified — the chain halted before
        # its verify step, so it claims nothing it did not
        # re-observe.
        self.assertEqual(len(sim.calls), 1)
        self.assertEqual(ledger["moves_played"], 0, ledger)

    def test_unreadable_board_mid_session_halts(self):
        # The board reads clean for the first turn, then one
        # cell goes to an unknown colour (a pop-up / redraw
        # failure over the board): the chain halts at the next
        # observe, with the one verified move banked and no
        # further click sent.
        sim = SimulatedMinesweeper(WIN_MINES, corrupt_from=4)
        skills_games.start_game_session(
            "minesweeper-classic", providers=sim.providers())
        self.assertTrue(self._wait_until_done(timeout=60))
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


class TestFirstProofCaps(_ProofSessionMixin, unittest.TestCase):
    def test_move_cap_trips_honestly(self):
        profile = skills_games.GAME_PROFILES["minesweeper-classic"]
        profile["caps"] = {"max_moves": 3, "max_minutes": 30,
                           "max_sessions": 1}
        sim = SimulatedMinesweeper(WIN_MINES)
        skills_games.start_game_session(
            "minesweeper-classic", providers=sim.providers())
        self.assertTrue(self._wait_until_done(timeout=60))
        ledger = self._read_ledger()
        # A cap is an ending with a summary, not an error:
        # exactly 3 verified moves, then the session ends.
        self.assertEqual(ledger["outcome"], "ended", ledger)
        self.assertEqual(ledger["moves_played"], 3, ledger)
        self.assertEqual(len(sim.calls), 3)
        self.assertIn("move cap reached (3 moves)",
                      ledger["halt_reason"] or "")

    def test_time_cap_gate_ends_the_session(self):
        # The time cap cannot wait 30 minutes in a test, so
        # it is pinned at the gate: a session started long
        # ago ends on the cap before any step is built.
        profile = skills_games.GAME_PROFILES["minesweeper-classic"]
        sim = SimulatedMinesweeper(WIN_MINES)
        state = skills_games._new_chain_state(
            profile, {"ok": True, "rect": RECT, "pid": 1234,
                      "title": "Minesweeper"}, "cap-test-1")
        state["started_at_monotonic"] = time.monotonic() - 2000
        kind, reason = skills_games._pre_turn_gate(
            state, sim.providers(), profile)
        self.assertEqual(kind, "end")
        self.assertIn("time cap reached (30 minutes)", reason)


class TestZeroFloodVerify(unittest.TestCase):
    """The 9c integration fix, pinned at the unit level:
    ``_verify_move_predicted`` must accept a 0-click's flood
    closure and refuse anything outside it."""

    def _state_for(self, action, row, col):
        profile = skills_games.GAME_PROFILES["minesweeper-classic"]
        state = skills_games._new_chain_state(
            profile, {"ok": True, "rect": RECT, "pid": 1234,
                      "title": "Minesweeper"}, "flood-test-1")
        state["last_move"] = {
            "action": action, "row": row, "col": col,
            "point": (col * CELL + 16, row * CELL + 16),
            "predicted": {"from": "covered", "to": "revealed"},
        }
        return state

    def _flooded(self, mines):
        sim = SimulatedMinesweeper(mines)
        sim.reveal(4, 4)
        return sim.values_board()

    def test_zero_click_flood_verifies(self):
        before = [["covered"] * COLS for _ in range(ROWS)]
        after = self._flooded(WIN_MINES)
        # The first click floods a whole region — dozens of
        # cells change, and every one of them is the predicted
        # flood closure of the clicked 0.
        changed = sum(1 for r in range(ROWS) for c in range(COLS)
                      if before[r][c] != after[r][c])
        self.assertGreater(changed, 10)
        state = self._state_for("reveal", 4, 4)
        ok, reason = skills_games._verify_move_predicted(
            state, before, after)
        self.assertTrue(ok, reason)

    def test_flood_plus_an_unrelated_change_fails(self):
        before = [["covered"] * COLS for _ in range(ROWS)]
        after = self._flooded(WIN_MINES)
        # One cell far from the flood changes too: a pop-up
        # click, a misread, a second move — whatever it is, it
        # is not the predicted change, so the move is
        # unverified.
        after[0][8] = "revealed 1"
        state = self._state_for("reveal", 4, 4)
        ok, reason = skills_games._verify_move_predicted(
            state, before, after)
        self.assertFalse(ok)
        self.assertIn("didn't predict", reason)

    def test_number_click_with_a_second_change_fails(self):
        # A numbered reveal changes exactly one cell: the old
        # strict rule still applies when the clicked cell is
        # not a 0, so a neighbour changing as well is a
        # failure, not a flood.
        before = [["covered"] * COLS for _ in range(ROWS)]
        before[4][4] = "covered"
        after = [["covered"] * COLS for _ in range(ROWS)]
        after[4][4] = "revealed 2"
        after[4][5] = "revealed 1"
        state = self._state_for("reveal", 4, 4)
        ok, reason = skills_games._verify_move_predicted(
            state, before, after)
        self.assertFalse(ok)
        self.assertIn("didn't predict", reason)

    def test_flood_that_flags_a_cell_fails(self):
        before = [["covered"] * COLS for _ in range(ROWS)]
        after = self._flooded(WIN_MINES)
        after[0][0] = "flagged"
        state = self._state_for("reveal", 4, 4)
        ok, reason = skills_games._verify_move_predicted(
            state, before, after)
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
