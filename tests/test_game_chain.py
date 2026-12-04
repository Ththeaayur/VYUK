"""Phase 9a — hands gap fixes (plan §6).

Headless tests for the four 9a additions, all on synthetic
inputs — nothing here captures a screen, clicks a real window,
or touches Win32:

- ``core/screen_qa.py``: ``read_cell_grid`` / ``calibrate_grid``
  on synthetic RGB frames (every cell value, unrecognised
  colours -> whole-board halt, calibration failure modes).
- ``core/skills_games_classic.py``: the Minesweeper solver
  (basic rules, frontier enumeration, 50/50 halt-and-ask,
  first move, win/lose detection).
- ``core/desktop/control_window.py``: move/resize verbs route
  to the pywinctl wrapper with read-back (the wrapper is
  faked; the Windows body is reached by patching the routed
  backend + platform check, as the Linux lab has no windows).
- ``core/desktop/control_system.py``: the UIPI integrity
  helper (fake Win32 system; the real system is covered only
  by the Windows verification checklist).

Per-stage timing recording (plan §4b shape).

The 9b driver owns ChainState; this helper is the recording
contract it implements, pinned here so the shape cannot drift:
one entry per move, one key per stage, total = the sum of the
five stages, present only once every stage has been recorded.

Phase 9b (composition + voice, plan §6) adds, in this file:

- ``core/brain/teach.py``: ``live_chain`` — the live-built
  chain primitive: same verify-before-next / halt-on-failure
  semantics as ``replay()``, but the next step is built live
  by a step builder instead of replaying a fixed sequence.
- ``core/skills_games.py``: the session driver — ChainState
  passing + re-parse (the board is re-read every observe,
  never assumed), ``GAME_PROFILES`` data shape + allowlist
  refusal, and the thin ``play_game`` tool.
"""

import os
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402

from core import screen_qa  # noqa: E402
from core import skills_games  # noqa: E402
from core import skills_games_classic as classic  # noqa: E402
from core.brain.teach import live_chain  # noqa: E402
from core.desktop import control_system  # noqa: E402
from core.desktop import control_window  # noqa: E402
from core.desktop import pywinctl_wrapper as pw  # noqa: E402

CELL = 32

# Test colour map: every face and glyph pairwise separable
# within its face group (the reader's validator enforces this).
# Flag-red deliberately EQUALS "revealed 3"-red — the face
# disambiguates them, and the map must accept that.
TEST_COLOURS = {
    "covered": [(120, 150, 190)],
    "flagged": [(255, 0, 0)],
    "revealed 0": [(225, 225, 225)],
    "revealed 1": [(0, 0, 255)],
    "revealed 2": [(0, 160, 0)],
    "revealed 3": [(255, 0, 0)],
    "revealed 4": [(0, 0, 140)],
    "revealed 5": [(140, 0, 0)],
    "revealed 6": [(0, 140, 140)],
    "revealed 7": [(0, 0, 0)],
    "revealed 8": [(130, 130, 130)],
    "mine-hit": [(220, 60, 60)],
}

_FACE_OF = {
    "covered": "covered",
    "flagged": "covered",
    "mine-hit": "mine-hit",
}
for _n in range(9):
    _FACE_OF[f"revealed {_n}"] = "revealed 0"


def _face_colour(value):
    return TEST_COLOURS[_FACE_OF[value]][0]


def _glyph_colour(value):
    if value in ("flagged",) or value.startswith("revealed "):
        if value == "revealed 0":
            return None
        return TEST_COLOURS[value][0]
    if value == "mine-hit":
        return (0, 0, 0)  # the mine glyph on the red face
    return None


def make_frame(values, cell=CELL, offset=(0, 0)):
    """Synthetic RGB frame for a grid of cell values.

    Each cell gets its face colour; number/flag/mine cells get
    a 9x9 glyph block at the centre (it hits the reader's 5x5
    lattice at 9 points, well above the 2-vote glyph bar).
    ``offset`` embeds the board in a larger frame.
    """
    rows, cols = len(values), len(values[0])
    height = offset[1] + rows * cell
    width = offset[0] + cols * cell
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    frame[:, :] = (10, 10, 10)  # surrounding desktop: near-black
    for r in range(rows):
        for c in range(cols):
            value = values[r][c]
            x0 = offset[0] + c * cell
            y0 = offset[1] + r * cell
            frame[y0:y0 + cell, x0:x0 + cell] = _face_colour(value)
            glyph = _glyph_colour(value)
            if glyph is not None:
                g0 = cell // 2 - 4
                frame[y0 + g0:y0 + g0 + 9,
                      x0 + g0:x0 + g0 + 9] = glyph
    return frame


def geometry_for(values, cell=CELL, offset=(0, 0)):
    return {"origin": offset, "cell_size": cell,
            "rows": len(values), "cols": len(values[0])}


def _all_values_board():
    return [
        ["covered", "flagged", "mine-hit"],
        ["revealed 0", "revealed 1", "revealed 2"],
        ["revealed 3", "revealed 4", "revealed 5"],
        ["revealed 6", "revealed 7", "revealed 8"],
    ]


# ------------------------------------------------------------------
# Per-stage timing recording (plan §4b shape).
#
# The 9b driver owns ChainState; this helper is the recording
# contract it implements, pinned here so the shape cannot drift:
# one entry per move, one key per stage, total = the sum of the
# five stages, present only once every stage has been recorded.
# ------------------------------------------------------------------

_STAGE_KEYS = ("capture_ms", "parse_ms", "decide_ms", "act_ms",
               "verify_ms")


def _new_move_timing(move_no):
    return {"move": move_no}


def _record_stage(timings, move_no, stage, ms):
    entry = next((e for e in timings if e["move"] == move_no), None)
    if entry is None:
        entry = _new_move_timing(move_no)
        timings.append(entry)
    entry[stage] = round(float(ms), 3)
    if all(key in entry for key in _STAGE_KEYS):
        entry["total_ms"] = round(
            sum(entry[key] for key in _STAGE_KEYS), 3)
    return entry


class TestReadCellGrid(unittest.TestCase):
    def test_reads_every_cell_value(self):
        values = _all_values_board()
        frame = make_frame(values)
        got = screen_qa.read_cell_grid(
            frame, geometry_for(values), TEST_COLOURS)
        self.assertTrue(got["ok"], got)
        self.assertEqual(got["board"], values)
        self.assertEqual(got["unknown_cells"], [])

    def test_accepts_frame_dict_and_pil_image(self):
        values = _all_values_board()
        frame = make_frame(values)
        got = screen_qa.read_cell_grid(
            {"ok": True, "frame": frame, "timestamp": 0.0,
             "monitor": 0, "region": (0, 0, 96, 128),
             "source": "fresh-grab", "backend": "test"},
            geometry_for(values), TEST_COLOURS)
        self.assertTrue(got["ok"], got)
        self.assertEqual(got["board"], values)
        from PIL import Image

        image = Image.fromarray(frame, "RGB")
        got = screen_qa.read_cell_grid(
            image, geometry_for(values), TEST_COLOURS)
        self.assertTrue(got["ok"], got)
        self.assertEqual(got["board"], values)

    def test_failed_grab_is_refused_not_parsed(self):
        got = screen_qa.read_cell_grid(
            {"ok": False, "reason": "engine_unavailable: no DXcam"},
            {"origin": (0, 0), "cell_size": 32, "rows": 9, "cols": 9},
            TEST_COLOURS)
        self.assertFalse(got["ok"])
        self.assertIn("engine_unavailable", got["reason"])

    def test_unrecognised_colour_halts_whole_board(self):
        values = [
            ["covered", "covered", "covered"],
            ["covered", "covered", "covered"],
            ["covered", "covered", "covered"],
        ]
        frame = make_frame(values)
        # The whole cell painted a green no signature knows.
        frame[32:64, 32:64] = (10, 200, 10)
        got = screen_qa.read_cell_grid(
            frame, geometry_for(values), TEST_COLOURS)
        self.assertFalse(got["ok"])
        self.assertEqual(got["unknown_cells"], [(1, 1)])
        self.assertIn("row 2, column 2", got["reason"])
        self.assertIn("stopped rather than guess", got["reason"])
        # The rest of the board still parsed — the failure names
        # the cell, it does not hide the board.
        self.assertEqual(got["board"][0][0], "covered")

    def test_tolerance_near_colour_parses_far_colour_halts(self):
        values = [["covered"]]
        frame = make_frame(values)
        # +10 per channel: within the default tolerance of 20.
        frame[:, :] = (130, 160, 200)
        got = screen_qa.read_cell_grid(
            frame, geometry_for(values), TEST_COLOURS)
        self.assertTrue(got["ok"], got)
        self.assertEqual(got["board"], [["covered"]])
        # +40 per channel: beyond tolerance of every signature.
        frame[:, :] = (160, 190, 230)
        got = screen_qa.read_cell_grid(
            frame, geometry_for(values), TEST_COLOURS)
        self.assertFalse(got["ok"])
        self.assertEqual(got["unknown_cells"], [(0, 0)])

    def test_single_stray_glyph_pixel_is_noise_not_a_flag(self):
        values = [["covered"]]
        frame = make_frame(values)
        # One flagged-red pixel exactly on a lattice point.
        frame[16, 16] = (255, 0, 0)
        got = screen_qa.read_cell_grid(
            frame, geometry_for(values), TEST_COLOURS)
        self.assertTrue(got["ok"], got)
        self.assertEqual(got["board"], [["covered"]])

    def test_two_glyphs_in_one_cell_is_unknown(self):
        values = [["revealed 0"]]
        frame = make_frame(values)
        # Blue block top-left, green block bottom-right: each
        # hits the lattice at 2+ points, so the cell claims two
        # numbers at once — ambiguous, never a coin flip.
        frame[8:13, 8:13] = (0, 0, 255)
        frame[20:25, 20:25] = (0, 160, 0)
        got = screen_qa.read_cell_grid(
            frame, geometry_for(values), TEST_COLOURS)
        self.assertFalse(got["ok"])
        self.assertEqual(got["unknown_cells"], [(0, 0)])

    def test_flag_red_and_three_red_share_a_face_group(self):
        # The elegant bit (plan §5a): flag-red and "3"-red are
        # the same RGB; the face disambiguates them, so both
        # cells must parse — and the map validator must accept
        # the map that lists red twice.
        values = [["flagged", "revealed 3"]]
        frame = make_frame(values)
        got = screen_qa.read_cell_grid(
            frame, geometry_for(values), TEST_COLOURS)
        self.assertTrue(got["ok"], got)
        self.assertEqual(got["board"], values)

    def test_geometry_errors_are_refused(self):
        frame = make_frame([["covered"] * 3] * 3)
        base = {"origin": (0, 0), "cell_size": 32, "rows": 3,
                "cols": 3}
        for bad in ({"rows": 0}, {"cols": 0}, {"cell_size": 2},
                    {"origin": (-1, 0)},
                    {"origin": (0, 0), "rows": 4},
                    {"cell_size": "32"}):
            geometry = dict(base)
            geometry.update(bad)
            got = screen_qa.read_cell_grid(frame, geometry,
                                           TEST_COLOURS)
            self.assertFalse(got["ok"], bad)
        # A 2x2 frame cannot hold a 3x3 board.
        got = screen_qa.read_cell_grid(
            np.zeros((10, 10, 3), dtype=np.uint8), base,
            TEST_COLOURS)
        self.assertFalse(got["ok"])

    def test_colour_map_errors_are_refused(self):
        frame = make_frame([["covered"]])
        geometry = {"origin": (0, 0), "cell_size": 32, "rows": 1,
                    "cols": 1}
        # Missing 'flagged': a flagged cell would be misread as
        # covered, so the map is refused upfront.
        incomplete = {k: v for k, v in TEST_COLOURS.items()
                      if k != "flagged"}
        got = screen_qa.read_cell_grid(frame, geometry, incomplete)
        self.assertFalse(got["ok"])
        self.assertIn("missing 'flagged'", got["reason"])
        # Classic map: covered and blank share one silver, so
        # the reader cannot tell them apart — refused, not
        # guessed.
        classic = dict(TEST_COLOURS)
        classic["revealed 0"] = [(120, 150, 190)]
        got = screen_qa.read_cell_grid(frame, geometry, classic)
        self.assertFalse(got["ok"])
        self.assertIn("cannot tell those faces apart", got["reason"])
        # A glyph the colour of its own face is unusable.
        bad_glyph = dict(TEST_COLOURS)
        bad_glyph["revealed 1"] = [(225, 225, 225)]
        got = screen_qa.read_cell_grid(frame, geometry, bad_glyph)
        self.assertFalse(got["ok"])
        self.assertIn("cannot be told from the face", got["reason"])

    def test_cell_centre(self):
        geometry = {"origin": (10, 20), "cell_size": 32,
                    "rows": 9, "cols": 9}
        self.assertEqual(screen_qa.cell_centre(geometry, 0, 0),
                         (26, 36))
        self.assertEqual(screen_qa.cell_centre(geometry, 8, 8),
                         (282, 292))
        self.assertIsNone(screen_qa.cell_centre(geometry, 9, 0))
        self.assertIsNone(screen_qa.cell_centre(geometry, 0, -1))
        self.assertIsNone(screen_qa.cell_centre({}, 0, 0))

    def test_revealed_cell_names(self):
        self.assertEqual(screen_qa.revealed_cell(0), "revealed 0")
        self.assertEqual(screen_qa.revealed_cell(8), "revealed 8")
        with self.assertRaises(ValueError):
            screen_qa.revealed_cell(9)

    def test_classic_number_colours_are_the_plan_hypothesis(self):
        colours = screen_qa.CLASSIC_NUMBER_COLOURS
        self.assertEqual(colours["revealed 1"], [(0, 0, 255)])
        self.assertEqual(colours["revealed 2"], [(0, 128, 0)])
        self.assertEqual(colours["revealed 3"], [(255, 0, 0)])
        self.assertEqual(colours["revealed 8"], [(128, 128, 128)])


class TestCalibrateGrid(unittest.TestCase):
    def _fresh_board(self, rows=9, cols=9, offset=(0, 0)):
        values = [["covered"] * cols for _ in range(rows)]
        return make_frame(values, offset=offset), values

    def test_finds_fresh_board_at_origin(self):
        frame, _values = self._fresh_board()
        got = screen_qa.calibrate_grid(
            frame, {"covered": (120, 150, 190), "rows": 9, "cols": 9})
        self.assertTrue(got["ok"], got)
        geometry = got["geometry"]
        self.assertEqual(geometry["origin"], (0, 0))
        self.assertEqual(geometry["cell_size"], 32)
        self.assertEqual((geometry["rows"], geometry["cols"]),
                         (9, 9))
        self.assertEqual(geometry["board_rect"], (0, 0, 288, 288))
        self.assertGreater(got["fill"], 0.9)

    def test_finds_board_offset_in_a_larger_frame(self):
        frame, _values = self._fresh_board(offset=(50, 30))
        got = screen_qa.calibrate_grid(
            frame, {"covered": (120, 150, 190), "rows": 9, "cols": 9})
        self.assertTrue(got["ok"], got)
        self.assertEqual(got["geometry"]["origin"], (50, 30))
        self.assertEqual(got["geometry"]["cell_size"], 32)

    def test_mid_game_board_calibrates_with_colour_map(self):
        values = [
            ["revealed 1", "revealed 1", "covered"],
            ["covered", "covered", "covered"],
            ["covered", "covered", "covered"],
        ]
        frame = make_frame(values)
        got = screen_qa.calibrate_grid(
            frame, {"covered": (120, 150, 190), "rows": 3, "cols": 3},
            colour_map=TEST_COLOURS)
        self.assertTrue(got["ok"], got)
        self.assertEqual(got["geometry"]["cell_size"], 32)

    def test_no_covered_pixels_is_wrong_mode_or_hidden_board(self):
        frame = np.zeros((288, 288, 3), dtype=np.uint8)
        frame[:, :] = (10, 10, 10)
        got = screen_qa.calibrate_grid(
            frame, {"covered": (120, 150, 190), "rows": 9, "cols": 9})
        self.assertFalse(got["ok"])
        self.assertIn("not visible", got["reason"])
        self.assertIn("Classic mode", got["reason"])

    def test_pop_up_breaking_the_fill_halts(self):
        frame, _values = self._fresh_board()
        # A white pop-up over the middle of the board: the
        # bounding box stays full-size, but only ~61% of it is
        # board-coloured — below the fill bar.
        frame[50:230, 50:230] = (255, 255, 255)
        got = screen_qa.calibrate_grid(
            frame, {"covered": (120, 150, 190), "rows": 9, "cols": 9})
        self.assertFalse(got["ok"])
        self.assertIn("covering part of the board", got["reason"])

    def test_pop_up_at_the_edge_shrinks_the_board(self):
        frame, _values = self._fresh_board()
        # A white pop-up over the right ~40%: the covered area
        # found is 170x288, not square cells for a 9x9 board —
        # still a halt, on the geometry branch.
        frame[0:288, 170:288] = (255, 255, 255)
        got = screen_qa.calibrate_grid(
            frame, {"covered": (120, 150, 190), "rows": 9, "cols": 9})
        self.assertFalse(got["ok"])
        self.assertIn("not square", got["reason"])
        self.assertIn("pop-up", got["reason"])

    def test_non_square_area_is_not_a_board(self):
        values = [["covered"] * 9 for _ in range(9)]
        frame = make_frame(values)[:256, :, :]  # 288 wide, 256 tall
        got = screen_qa.calibrate_grid(
            frame, {"covered": (120, 150, 190), "rows": 9, "cols": 9})
        self.assertFalse(got["ok"])
        self.assertIn("not square", got["reason"])

    def test_anchor_errors_are_refused(self):
        frame, _values = self._fresh_board()
        for anchors in ({}, {"covered": (120, 150, 190)},
                        {"covered": (120, 150), "rows": 9, "cols": 9},
                        {"covered": (120, 150, 190), "rows": 0,
                         "cols": 9},
                        {"covered": (120, 150, 190), "rows": 9,
                         "cols": 9, "min_fill": "high"}):
            got = screen_qa.calibrate_grid(frame, anchors)
            self.assertFalse(got["ok"], anchors)

    def test_calibrated_geometry_reads_the_board(self):
        # Calibrate, then read with the derived geometry: the
        # two 9a functions compose end to end.
        values = [
            ["revealed 1", "covered", "covered"],
            ["covered", "covered", "covered"],
            ["covered", "covered", "covered"],
        ]
        frame = make_frame(values)
        found = screen_qa.calibrate_grid(
            frame, {"covered": (120, 150, 190), "rows": 3, "cols": 3},
            colour_map=TEST_COLOURS)
        self.assertTrue(found["ok"], found)
        parsed = screen_qa.read_cell_grid(
            frame, found["geometry"], TEST_COLOURS)
        self.assertTrue(parsed["ok"], parsed)
        self.assertEqual(parsed["board"], values)


class TestMinesweeperSolver(unittest.TestCase):
    def test_first_move_is_the_centre(self):
        board = [["covered"] * 9 for _ in range(9)]
        move = classic.minesweeper_safe_move(board)
        self.assertEqual(move, {"action": "reveal", "row": 4,
                                "col": 4,
                                "reason": "first move — the centre "
                                          "cell of an untouched board"})

    def test_basic_rule_reveals_when_flags_account_for_number(self):
        board = [
            ["revealed 1", "flagged", "covered"],
            ["covered", "covered", "covered"],
            ["covered", "covered", "covered"],
        ]
        move = classic.minesweeper_safe_move(board)
        self.assertEqual((move["action"], move["row"], move["col"]),
                         ("reveal", 1, 0))

    def test_basic_rule_flags_when_all_covered_are_mines(self):
        # A "1" with exactly one covered neighbour: covered +
        # flagged == number, so that neighbour is a mine.
        board = [["revealed 1", "covered"]]
        move = classic.minesweeper_safe_move(board)
        self.assertEqual((move["action"], move["row"], move["col"]),
                         ("flag", 0, 1))

    def test_zero_reveals_its_neighbours(self):
        board = [
            ["revealed 0", "covered", "covered"],
            ["covered", "covered", "covered"],
        ]
        move = classic.minesweeper_safe_move(board)
        self.assertEqual((move["action"], move["row"], move["col"]),
                         ("reveal", 0, 1))

    def test_frontier_enumeration_finds_the_safe_centre(self):
        # Classic 1-2-1: the middle cell is safe in every
        # consistent placement; the basic rules cannot see it.
        board = [
            ["revealed 1", "revealed 2", "revealed 1"],
            ["covered", "covered", "covered"],
            ["covered", "covered", "covered"],
        ]
        move = classic.minesweeper_safe_move(board)
        self.assertEqual((move["action"], move["row"], move["col"]),
                         ("reveal", 1, 1))

    def test_frontier_enumeration_proves_a_mine(self):
        # 1-1-1: the middle frontier cell is a mine in the only
        # consistent placement — and the two outer cells are
        # safe, so the solver reveals one of those first.
        board = [
            ["revealed 1", "revealed 1", "revealed 1"],
            ["covered", "covered", "covered"],
            ["covered", "covered", "covered"],
        ]
        move = classic.minesweeper_safe_move(board)
        self.assertEqual((move["action"], move["row"], move["col"]),
                         ("reveal", 1, 0))
        # The enumeration itself proves the mine: tested at the
        # helper level, where the placement set is exact.
        safe, mines, placements = classic._minesweeper_enumerate(
            [(1, 0), (1, 1), (1, 2)],
            [({(1, 0), (1, 1)}, 1), ({(1, 1), (1, 2)}, 1),
             ({(1, 0), (1, 1), (1, 2)}, 1)],
            deadline=time.monotonic() + 5)
        self.assertEqual(safe, {(1, 0), (1, 2)})
        self.assertEqual(mines, {(1, 1)})
        self.assertEqual(placements, 1)

    def test_fifty_fifty_board_halts_and_asks(self):
        # One "1" with three covered neighbours: each could be
        # the mine, none is proven safe. NEVER a guess.
        board = [
            ["revealed 1", "covered"],
            ["covered", "covered"],
        ]
        self.assertIsNone(classic.minesweeper_safe_move(board))
        self.assertEqual(
            classic.minesweeper_ambiguous_cells(board),
            [(0, 1), (1, 0), (1, 1)])

    def test_contradictory_board_halts(self):
        # A "1" and a "2" seeing the same two cells: no
        # placement satisfies both — a misread, not a move.
        # Note the "2" alone would flag by the basic rule; the
        # consistency gate vetoes it, because a wrong flag lands
        # exactly as predicted and the verify step cannot catch
        # it.
        board = [
            ["revealed 1", "covered", "covered"],
            ["revealed 2", "covered", "covered"],
        ]
        self.assertIsNone(classic.minesweeper_safe_move(board))
        # The enumeration itself reports zero placements.
        safe, mines, placements = classic._minesweeper_enumerate(
            [(0, 1), (1, 1)],
            [({(0, 1), (1, 1)}, 1), ({(0, 1), (1, 1)}, 2)],
            deadline=time.monotonic() + 5)
        self.assertEqual((safe, mines, placements),
                         (set(), set(), 0))

    def test_unknown_cell_halts(self):
        board = [
            ["revealed 1", "unknown"],
            ["covered", "covered"],
        ]
        self.assertIsNone(classic.minesweeper_safe_move(board))
        self.assertEqual(
            classic.minesweeper_board_status(board), "unknown")

    def test_oversized_frontier_is_not_enumerated(self):
        # A row of "1"s over a 30-wide covered frontier: one
        # linked component of 30 cells, over the bound. The
        # solver says None instead of burning the decide budget.
        board = ([["revealed 1"] * 30]
                 + [["covered"] * 30 for _ in range(2)])
        self.assertIsNone(classic.minesweeper_safe_move(
            board, frontier_limit=5))

    def test_expired_deadline_halts_enumeration(self):
        board = [
            ["revealed 1", "revealed 2", "revealed 1"],
            ["covered", "covered", "covered"],
            ["covered", "covered", "covered"],
        ]
        # timeout 0: the deadline is already past, so the
        # enumeration proves nothing this turn.
        self.assertIsNone(classic.minesweeper_safe_move(
            board, timeout_ms=0))
        safe, mines, placements = classic._minesweeper_enumerate(
            [(1, 0), (1, 1), (1, 2)],
            [({(1, 0), (1, 1)}, 1)],
            deadline=0.0)
        self.assertEqual((safe, mines, placements),
                         (None, None, None))

    def test_board_status(self):
        won = [["revealed 1"] * 3 for _ in range(3)]
        won[0][0] = "covered"  # the one mine, still unrevealed
        self.assertEqual(
            classic.minesweeper_board_status(won, mine_count=1),
            "won")
        self.assertEqual(
            classic.minesweeper_board_status(won), "playing")
        lost = [["covered"] * 3 for _ in range(3)]
        lost[1][1] = "mine-hit"
        self.assertEqual(
            classic.minesweeper_board_status(lost), "lost")
        playing = [["revealed 1", "covered"],
                   ["covered", "covered"]]
        self.assertEqual(
            classic.minesweeper_board_status(playing), "playing")
        self.assertEqual(
            classic.minesweeper_board_status("not a board"),
            "unknown")
        self.assertEqual(
            classic.minesweeper_board_status([["covered"],
                                              ["covered", "covered"]]),
            "unknown")

    def test_describe_board(self):
        board = [
            ["revealed 1", "flagged", "covered"],
            ["covered", "covered", "covered"],
        ]
        words = classic.minesweeper_describe_board(
            board, mine_count=1)
        self.assertIn("2x3 board", words)
        self.assertIn("1 cell(s) revealed", words)
        self.assertIn("1 flag(s) placed", words)
        self.assertIn("playing", words)
        self.assertEqual(
            classic.minesweeper_describe_board("nope"),
            "the board could not be read.")

    def test_ambiguous_cells_empty_without_frontier(self):
        board = [["covered"] * 3 for _ in range(3)]
        self.assertEqual(classic.minesweeper_ambiguous_cells(board),
                         [])
        self.assertEqual(
            classic.minesweeper_ambiguous_cells("nope"), [])


class _FakeWindowSystem:
    """Fake windows for control_window: the routed backend and
    the platform check are patched away, so the Windows body
    runs headless; the pywinctl wrapper is faked too."""

    WINDOWS = [(101, "Notepad"), (104, "Notepad"),
               (102, "Calculator"), (103, "Calculator Pro")]

    def __init__(self):
        self.calls = []
        self.move_result = {
            "ok": True,
            "geometry": {"left": 500, "top": 400, "width": 400,
                         "height": 300},
            "reason": None}
        self.resize_result = {
            "ok": True,
            "geometry": {"left": 300, "top": 300, "width": 1000,
                         "height": 800},
            "reason": None}

    def move(self, handle, left, top, width=None, height=None,
             backend=None):
        self.calls.append(("move", handle, left, top, width, height))
        result = dict(self.move_result)
        if result["ok"]:
            result["geometry"] = {
                "left": left, "top": top,
                "width": width if width is not None else 400,
                "height": height if height is not None else 300}
        return result

    def resize(self, handle, width, height, backend=None):
        self.calls.append(("resize", handle, width, height))
        result = dict(self.resize_result)
        if result["ok"]:
            result["geometry"] = {"left": 300, "top": 300,
                                  "width": width, "height": height}
        return result


class TestWindowMoveResize(unittest.TestCase):
    def setUp(self):
        self.fake = _FakeWindowSystem()
        self._orig = (
            control_window._routed_backend,
            control_window._is_windows,
            control_window._enum_windows,
            control_window._input_blocked,
            pw.move, pw.resize)
        control_window._routed_backend = lambda: None
        control_window._is_windows = lambda: True
        control_window._enum_windows = lambda: list(
            self.fake.WINDOWS)
        control_window._input_blocked = lambda: None
        pw.move = self.fake.move
        pw.resize = self.fake.resize

    def tearDown(self):
        (control_window._routed_backend,
         control_window._is_windows,
         control_window._enum_windows,
         control_window._input_blocked,
         pw.move, pw.resize) = self._orig

    def test_move_routes_to_wrapper_with_read_back(self):
        text = control_window.window_control(
            "move", "Calculator", left=500, top=400)
        self.assertIn("Moved window: Calculator", text)
        self.assertIn("(500, 400, 400x300)", text)
        self.assertIn("exact title match", text)
        self.assertEqual(
            self.fake.calls,
            [("move", 102, 500, 400, None, None)])

    def test_move_and_resize_in_one_call(self):
        text = control_window.window_control(
            "move", "Calculator", left=10, top=20, width=900,
            height=700)
        self.assertIn("(10, 20, 900x700)", text)
        self.assertEqual(
            self.fake.calls,
            [("move", 102, 10, 20, 900, 700)])

    def test_resize_routes_to_wrapper_with_read_back(self):
        text = control_window.window_control(
            "resize", "Calculator", width=1000, height=800)
        self.assertIn("Resized window: Calculator", text)
        self.assertIn("(300, 300, 1000x800)", text)
        self.assertEqual(
            self.fake.calls, [("resize", 102, 1000, 800)])

    def test_wrapper_failure_is_reported_not_claimed(self):
        self.fake.move_result = {
            "ok": False,
            "geometry": {"left": 300, "top": 300, "width": 400,
                         "height": 300},
            "reason": "move_did_not_land: asked (500, 400), read "
                      "back (300, 300)"}
        text = control_window.window_control(
            "move", "Calculator", left=500, top=400)
        self.assertIn("Could not move 'Calculator'", text)
        self.assertIn("move_did_not_land", text)
        self.assertNotIn("Moved window", text)

    def test_ambiguous_title_moves_nothing(self):
        text = control_window.window_control(
            "move", "Notepad", left=500, top=400)
        self.assertIn("2 windows match 'Notepad'", text)
        self.assertIn("won't guess", text)
        self.assertEqual(self.fake.calls, [])

    def test_no_match_moves_nothing(self):
        text = control_window.window_control(
            "resize", "No Such Window", width=100, height=100)
        self.assertIn("No window found", text)
        self.assertEqual(self.fake.calls, [])

    def test_missing_coordinates_are_refused(self):
        for kwargs in ({}, {"left": 10}, {"top": 20},
                       {"width": 100}, {"height": 100},
                       {"width": 100, "height": 100}):
            text = control_window.window_control(
                "move", "Calculator", **kwargs)
            self.assertIn("needs", text, kwargs)
            self.assertNotIn("Moved window", text)
        self.assertEqual(self.fake.calls, [])
        text = control_window.window_control("resize", "Calculator")
        self.assertIn("needs width and height", text)
        self.assertEqual(self.fake.calls, [])

    def test_half_geometry_is_refused(self):
        text = control_window.window_control(
            "move", "Calculator", left=10, top=20, width=900)
        self.assertIn("both width and height", text)
        self.assertEqual(self.fake.calls, [])

    def test_non_integer_coordinates_are_refused(self):
        for kwargs in ({"left": "east", "top": 20},
                       {"left": 10.5, "top": 20},
                       {"left": True, "top": 20}):
            text = control_window.window_control(
                "move", "Calculator", **kwargs)
            self.assertIn("whole-number", text, kwargs)
        self.assertEqual(self.fake.calls, [])

    def test_failsafe_blocks_move_and_resize(self):
        control_window._input_blocked = lambda: (
            "Stopped: the failsafe has tripped.")
        text = control_window.window_control(
            "move", "Calculator", left=1, top=2)
        self.assertIn("failsafe has tripped", text)
        self.assertEqual(self.fake.calls, [])

    def test_unknown_action_names_the_valid_verbs(self):
        text = control_window.window_control("teleport", "Calc")
        self.assertIn("Unknown window action", text)
        self.assertIn("move", text)
        self.assertIn("resize", text)


class _FakeIntegritySystem:
    """Fake Win32 token system: {pid-or-None: rid}."""

    def __init__(self, levels):
        self.levels = dict(levels)
        self.closed = []

    def current_process(self):
        return None

    def open_process(self, pid):
        if pid not in self.levels:
            raise OSError(
                f"could not open process {pid} (no such process)")
        return pid

    def open_process_token(self, handle):
        return handle

    def token_integrity_rid(self, token):
        return self.levels[token]

    def close(self, handle):
        self.closed.append(handle)


class TestProcessIntegrityLevel(unittest.TestCase):
    def test_unavailable_off_windows_is_honest(self):
        got = control_system.get_process_integrity_level()
        self.assertFalse(got["ok"])
        self.assertIn("not Windows", got["reason"])

    def test_integrity_names(self):
        self.assertEqual(control_system.integrity_name(0x1000),
                         "low")
        self.assertEqual(control_system.integrity_name(0x2000),
                         "medium")
        self.assertEqual(control_system.integrity_name(0x3000),
                         "high")
        self.assertEqual(control_system.integrity_name(0x4000),
                         "system")
        self.assertEqual(control_system.integrity_name(0x2500),
                         "unknown (0x2500)")

    def test_reads_level_through_the_fake_system(self):
        system = _FakeIntegritySystem({1234: 0x2000, None: 0x2000})
        got = control_system.get_process_integrity_level(
            1234, system=system)
        self.assertEqual(got, {"ok": True, "pid": 1234,
                               "integrity": "medium", "rid": 0x2000,
                               "elevated": False})
        # Token handle and process handle are both closed (the
        # fake uses the pid for both, so it records two closes).
        self.assertEqual(system.closed, [1234, 1234])
        high = control_system.get_process_integrity_level(
            1234, system=_FakeIntegritySystem({1234: 0x3000}))
        self.assertTrue(high["elevated"])
        self.assertEqual(high["integrity"], "high")

    def test_own_process_reads_without_closing_the_handle(self):
        system = _FakeIntegritySystem({None: 0x2000})
        got = control_system.get_process_integrity_level(
            system=system)
        self.assertTrue(got["ok"])
        self.assertEqual(got["integrity"], "medium")
        # The current-process pseudo-handle must never be
        # closed: the fake records closes, and there are none.
        self.assertEqual(system.closed, [])

    def test_unopenable_process_is_an_honest_failure(self):
        system = _FakeIntegritySystem({1234: 0x2000})
        got = control_system.get_process_integrity_level(
            9999, system=system)
        self.assertFalse(got["ok"])
        self.assertIn("could not open process 9999", got["reason"])

    def test_bad_pid_is_refused(self):
        system = _FakeIntegritySystem({})
        for pid in ("abc", -1, True, 1.5):
            got = control_system.get_process_integrity_level(
                pid, system=system)
            self.assertFalse(got["ok"], pid)

    def test_elevated_game_is_diagnosed_as_blocked(self):
        # Game at high, VYUK at medium: UIPI drops the input.
        system = _FakeIntegritySystem({100: 0x3000, None: 0x2000})
        got = control_system.diagnose_input_blocked(
            100, system=system)
        self.assertTrue(got["blocked"])
        self.assertTrue(got["checked"])
        self.assertIn("running as Administrator", got["reason"])
        self.assertIn("UIPI", got["reason"])
        self.assertIn("without elevation", got["reason"])
        self.assertEqual(got["target"]["integrity"], "high")
        self.assertEqual(got["own"]["integrity"], "medium")

    def test_same_level_game_is_not_blocked(self):
        system = _FakeIntegritySystem({100: 0x2000, None: 0x2000})
        got = control_system.diagnose_input_blocked(
            100, system=system)
        self.assertFalse(got["blocked"])
        self.assertTrue(got["checked"])
        self.assertIn("not blocked by UIPI", got["reason"])

    def test_higher_vyuk_than_game_is_not_blocked(self):
        system = _FakeIntegritySystem({100: 0x1000, None: 0x3000})
        got = control_system.diagnose_input_blocked(
            100, system=system)
        self.assertFalse(got["blocked"])

    def test_unreadable_target_fails_closed(self):
        system = _FakeIntegritySystem({None: 0x2000})
        got = control_system.diagnose_input_blocked(
            9999, system=system)
        self.assertTrue(got["blocked"])
        self.assertFalse(got["checked"])
        self.assertIn("refuses to start", got["reason"])
        self.assertIsNone(got["target"])

    def test_unreadable_off_windows_fails_closed(self):
        got = control_system.diagnose_input_blocked(1234)
        self.assertTrue(got["blocked"])
        self.assertFalse(got["checked"])
        self.assertIn("not Windows", got["reason"])


class TestStageTimings(unittest.TestCase):
    def test_timing_entry_shape_and_total(self):
        timings = []
        _record_stage(timings, 1, "capture_ms", 120.5)
        _record_stage(timings, 1, "parse_ms", 45.25)
        _record_stage(timings, 1, "decide_ms", 3.0)
        _record_stage(timings, 1, "act_ms", 60.0)
        # No total until every stage is recorded.
        self.assertNotIn("total_ms", timings[0])
        entry = _record_stage(timings, 1, "verify_ms", 180.75)
        self.assertEqual(len(timings), 1)
        self.assertEqual(entry["move"], 1)
        self.assertAlmostEqual(entry["total_ms"], 409.5)
        # A second move gets its own entry.
        _record_stage(timings, 2, "capture_ms", 100.0)
        self.assertEqual(len(timings), 2)
        self.assertEqual(timings[1]["move"], 2)
        self.assertNotIn("total_ms", timings[1])

    def test_parse_stage_meets_its_budget(self):
        values = [["covered"] * 9 for _ in range(9)]
        values[0][0] = "revealed 1"
        frame = make_frame(values)
        geometry = geometry_for(values)
        start = time.perf_counter()
        got = screen_qa.read_cell_grid(frame, geometry, TEST_COLOURS)
        parse_ms = (time.perf_counter() - start) * 1000
        self.assertTrue(got["ok"], got)
        self.assertLessEqual(parse_ms, 300,
                             "parse budget is 300 ms (plan §4e)")

    def test_decide_stage_meets_its_budget(self):
        board = [
            ["revealed 1", "revealed 2", "revealed 1"],
            ["covered", "covered", "covered"],
            ["covered", "covered", "covered"],
        ]
        start = time.perf_counter()
        move = classic.minesweeper_safe_move(board)
        decide_ms = (time.perf_counter() - start) * 1000
        self.assertIsNotNone(move)
        self.assertLessEqual(decide_ms, 100,
                             "decide budget is 100 ms (plan §4e)")

    def test_read_then_decide_compose(self):
        # The observe -> decide contract: the parsed board feeds
        # the solver, and the move it returns is a covered cell
        # on the board that was just read.
        values = [
            ["revealed 1", "flagged", "covered"],
            ["covered", "covered", "covered"],
            ["covered", "covered", "covered"],
        ]
        frame = make_frame(values)
        parsed = screen_qa.read_cell_grid(
            frame, geometry_for(values), TEST_COLOURS)
        self.assertTrue(parsed["ok"], parsed)
        timings = []
        start = time.perf_counter()
        move = classic.minesweeper_safe_move(parsed["board"])
        _record_stage(timings, 1, "decide_ms",
                      (time.perf_counter() - start) * 1000)
        self.assertIsNotNone(move)
        self.assertEqual(
            parsed["board"][move["row"]][move["col"]], "covered")


# ------------------------------------------------------------------
# Phase 9b — live_chain() semantics (plan §4).
#
# The fake executor records every call and answers {"ok": True}
# unless told otherwise; the fake read table answers from a
# dict. Nothing here touches a real tool.
# ------------------------------------------------------------------

def _fake_executor(calls, outcomes=None, raises_on=None):
    def run(tool, args):
        calls.append((tool, dict(args)))
        if raises_on is not None and tool == raises_on:
            raise RuntimeError("the tool raised")
        outcome = (outcomes or {}).get(tool)
        if outcome is None:
            outcome = {"ok": True, "result": "done"}
        return outcome

    return run


class TestLiveChain(unittest.TestCase):
    def test_runs_steps_in_order_and_passes_state(self):
        calls = []
        reads = {"read_number": lambda args: {"value": 7}}
        built = []

        def builder(state):
            step_no = len(built) + 1
            built.append(step_no)
            if step_no == 1:
                return {"read": "read_number", "args": {},
                        "verify": {"kind": "field_equals",
                                   "field": "value", "value": 7},
                        "store_as": "first",
                        "detail": "read the number"}
            if step_no == 2:
                # The second step's args are built from the
                # first step's stored result — ChainState passing.
                return {"tool": "echo", "args": {
                            "value": state["first"]["value"]},
                        "verify": {"kind": "ok"},
                        "store_as": "second",
                        "detail": "echo the number"}
            return None

        result = live_chain(
            builder, _fake_executor(calls), {}, reads=reads,
            available_tools={"echo"})
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.steps_completed, 2)
        self.assertEqual([e["kind"] for e in result.step_results],
                         ["read", "tool"])
        self.assertEqual(calls, [("echo", {"value": 7})])
        self.assertTrue(all(e["verified"]
                            for e in result.step_results))

    def test_failed_verification_halts_before_later_step(self):
        calls = []
        built = []

        def builder(state):
            step_no = len(built) + 1
            built.append(step_no)
            if step_no == 1:
                return {"tool": "first_tool", "args": {},
                        "verify": {"kind": "ok"}}
            if step_no == 2:
                return {"tool": "second_tool", "args": {},
                        "verify": {"kind": "field_equals",
                                   "field": "value", "value": 99}}
            return {"tool": "third_tool", "args": {},
                    "verify": {"kind": "ok"}}

        result = live_chain(
            builder, _fake_executor(
                calls, outcomes={"second_tool": {"value": 1}}),
            {}, available_tools={"first_tool", "second_tool",
                                "third_tool"})
        self.assertEqual(result.status, "halted")
        # Attempted 2, verified 1: the failed step's entry is
        # recorded with verified False, the third step never ran.
        self.assertEqual(result.steps_completed, 1)
        self.assertEqual(len(result.step_results), 2)
        self.assertTrue(result.step_results[0]["verified"])
        self.assertFalse(result.step_results[1]["verified"])
        self.assertEqual(built, [1, 2])
        self.assertEqual([c[0] for c in calls],
                         ["first_tool", "second_tool"])

    def test_builder_halt_halts_with_reason(self):
        calls = []

        def builder(state):
            if not calls:
                return {"tool": "first_tool", "args": {},
                        "verify": {"kind": "ok"}}
            return {"halt": "the board is ambiguous — I never guess"}

        result = live_chain(
            builder, _fake_executor(calls), {},
            available_tools={"first_tool"})
        self.assertEqual(result.status, "halted")
        self.assertEqual(result.steps_completed, 1)
        self.assertIn("ambiguous", result.reason)

    def test_stop_check_trips_mid_chain(self):
        calls = []
        checks = {"n": 0}

        def builder(state):
            if len(calls) == 0:
                return {"tool": "first_tool", "args": {},
                        "verify": {"kind": "ok"}}
            return {"tool": "second_tool", "args": {},
                    "verify": {"kind": "ok"}}

        def stop_check():
            # The check runs before each step is built: clear
            # for the first step, tripped by the time the
            # second would be built — so no further input runs.
            checks["n"] += 1
            return checks["n"] > 1

        result = live_chain(
            builder, _fake_executor(calls), {},
            available_tools={"first_tool", "second_tool"},
            stop_check=stop_check)
        self.assertEqual(result.status, "halted")
        self.assertEqual(result.steps_completed, 1)
        self.assertEqual([c[0] for c in calls], ["first_tool"])
        self.assertIn("stopped", result.reason)

    def test_per_step_ms_recorded(self):
        def builder(state):
            if "done" not in state:
                state["done"] = True
                return {"tool": "first_tool", "args": {},
                        "verify": {"kind": "ok"}}
            return None

        result = live_chain(builder, _fake_executor([]), {},
                            available_tools={"first_tool"})
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(result.step_results), 1)
        entry = result.step_results[0]
        self.assertIn("ms", entry)
        self.assertIsInstance(entry["ms"], float)
        self.assertGreaterEqual(entry["ms"], 0.0)

    def test_unknown_tool_refused_before_anything_runs(self):
        calls = []

        def builder(state):
            return {"tool": "no_such_tool", "args": {},
                    "verify": {"kind": "ok"}}

        result = live_chain(builder, _fake_executor(calls), {},
                            available_tools={"click_anywhere"})
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.steps_completed, 0)
        self.assertEqual(calls, [])
        self.assertIn("no_such_tool", result.reason)

    def test_unknown_read_halts(self):
        def builder(state):
            return {"read": "no_such_read", "args": {},
                    "verify": {"kind": "ok"}}

        result = live_chain(builder, _fake_executor([]), {}, reads={})
        self.assertEqual(result.status, "halted")
        self.assertEqual(result.steps_completed, 0)
        self.assertIn("no_such_read", result.reason)

    def test_max_steps_bound_halts(self):
        def builder(state):
            return {"tool": "first_tool", "args": {},
                    "verify": {"kind": "ok"}}

        result = live_chain(builder, _fake_executor([]), {},
                            available_tools={"first_tool"},
                            max_steps=3)
        self.assertEqual(result.status, "halted")
        self.assertEqual(result.steps_completed, 3)
        self.assertIn("3-step", result.reason)

    def test_executor_raise_halts_without_later_steps(self):
        calls = []
        built = []

        def builder(state):
            built.append(len(built) + 1)
            if len(built) == 1:
                return {"tool": "first_tool", "args": {},
                        "verify": {"kind": "ok"}}
            return {"tool": "second_tool", "args": {},
                    "verify": {"kind": "ok"}}

        result = live_chain(
            builder, _fake_executor(calls, raises_on="second_tool"),
            {}, available_tools={"first_tool", "second_tool"})
        self.assertEqual(result.status, "halted")
        self.assertEqual(result.steps_completed, 1)
        self.assertEqual(built, [1, 2])
        self.assertIn("second_tool", result.reason)

    def test_builder_raise_halts(self):
        def builder(state):
            raise RuntimeError("the builder broke")

        result = live_chain(builder, _fake_executor([]), {})
        self.assertEqual(result.status, "halted")
        self.assertEqual(result.steps_completed, 0)
        self.assertIn("could not build", result.reason)


# ------------------------------------------------------------------
# Phase 9b — ChainState passing + re-parse (plan §4b/§4g).
#
# The driver re-reads the board on every observe through fake
# providers: fake frames are built with make_frame, using only
# cell values whose colours agree between the test map and the
# profile map (covered / flagged / revealed 0, 1, 3, 7 /
# mine-hit), so the parse is the profile's own.
# ------------------------------------------------------------------

def _all_covered_board(rows=9, cols=9):
    return [["covered"] * cols for _ in range(rows)]


def _fake_turn_providers(frames):
    """Providers for one turn: the capture returns each frame in
    order (observe, then verify); everything else is a stub."""
    calls = {"captures": 0, "executor": []}

    def capture(rect):
        frame = frames[min(calls["captures"], len(frames) - 1)]
        calls["captures"] += 1
        return {"ok": True, "frame": frame, "timestamp": 0.0,
                "monitor": 0, "region": tuple(rect),
                "source": "fresh-grab", "backend": "test"}

    def executor(tool, args):
        calls["executor"].append((tool, dict(args)))
        return {"ok": True, "result": "done"}

    return {
        "capture": capture,
        "capture_block": lambda: None,
        "active_title": lambda: "Active window: Minesweeper",
        "cursor_pos": lambda: (0, 0),
        "integrity": lambda pid: {"blocked": False, "checked": True},
        "fence": lambda x, y, rect: (True, {}),
        "executor": executor,
        "available_tools": lambda: ["click_anywhere",
                                    "mouse_control"],
        "clock": time.monotonic,
        "calls": calls,
    }


def _fake_chain_state():
    profile = skills_games.GAME_PROFILES["minesweeper-classic"]
    found = {"ok": True, "rect": (0, 0, 288, 288), "pid": 1234,
             "title": "Minesweeper"}
    return skills_games._new_chain_state(profile, found, "test-1")


class TestChainStateReparse(unittest.TestCase):
    def test_observe_reparses_every_time_never_assumes(self):
        first = _all_covered_board()
        second = _all_covered_board()
        second[0][0] = "revealed 1"
        providers = _fake_turn_providers(
            [make_frame(first), make_frame(second)])
        state = _fake_chain_state()
        first_read = skills_games._read_observe_board(
            {}, state=state, providers=providers)
        self.assertTrue(first_read["ok"], first_read)
        self.assertEqual(first_read["board"], first)
        self.assertIsNotNone(state["geometry"])
        geometry = state["geometry"]
        second_read = skills_games._read_observe_board(
            {}, state=state, providers=providers)
        self.assertTrue(second_read["ok"], second_read)
        # The second board is freshly parsed, not the cached
        # first board — and the geometry is the same cached one.
        self.assertEqual(second_read["board"], second)
        self.assertNotEqual(second_read["board_hash"],
                            first_read["board_hash"])
        self.assertIs(state["geometry"], geometry)

    def test_one_turn_observe_decide_act_verify(self):
        before = _all_covered_board()
        after = _all_covered_board()
        after[4][4] = "revealed 1"
        providers = _fake_turn_providers(
            [make_frame(before), make_frame(after)])
        state = _fake_chain_state()
        started = time.monotonic()
        result = skills_games._run_one_turn(state, providers)
        skills_games._stamp_turn_results(state, result)
        skills_games._record_turn_timing(
            state, result, started, providers)
        self.assertEqual(result.status, "completed", result.reason)
        # One verified move, recorded in the transcript with a
        # decide entry after the observe it followed.
        self.assertEqual(len(state["moves"]), 1)
        move = state["moves"][0]
        self.assertEqual((move["row"], move["col"]), (4, 4))
        self.assertEqual(move["action"], "reveal")
        self.assertTrue(move["verified"])
        kinds = [e["kind"] for e in state["transcript"]]
        self.assertEqual(kinds, ["read", "decide", "tool", "read"])
        self.assertTrue(all(e["verified"]
                            for e in state["transcript"]))
        # The act went through click_anywhere by point, at the
        # centre cell's screen point, with confirm.
        calls = providers["calls"]["executor"]
        self.assertEqual(len(calls), 1)
        tool, args = calls[0]
        self.assertEqual(tool, "click_anywhere")
        self.assertEqual(args["target"], "144,144")
        self.assertEqual(args["by"], "point")
        self.assertTrue(args["confirm"])
        # Per-stage timings: every stage recorded, total present.
        self.assertEqual(len(state["timings"]), 1)
        timing = state["timings"][0]
        for key in ("capture_ms", "parse_ms", "decide_ms",
                    "act_ms", "verify_ms", "total_ms"):
            self.assertIn(key, timing)
            self.assertGreaterEqual(timing[key], 0.0)

    def test_verify_rejects_an_unchanged_board(self):
        before = _all_covered_board()
        state = _fake_chain_state()
        state["last_move"] = {"action": "reveal", "row": 4, "col": 4,
                              "point": (144, 144),
                              "predicted": {"from": "covered",
                                            "to": "revealed"}}
        ok, reason = skills_games._verify_move_predicted(
            state, before, before)
        self.assertFalse(ok)
        self.assertIn("did not change", reason)

    def test_verify_rejects_a_wrong_cell_change(self):
        before = _all_covered_board()
        after = _all_covered_board()
        after[0][0] = "revealed 1"
        state = _fake_chain_state()
        state["last_move"] = {"action": "reveal", "row": 4, "col": 4,
                              "point": (144, 144),
                              "predicted": {"from": "covered",
                                            "to": "revealed"}}
        ok, reason = skills_games._verify_move_predicted(
            state, before, after)
        self.assertFalse(ok)
        self.assertIn("did not reveal", reason)

    def test_verify_accepts_a_flag(self):
        before = _all_covered_board()
        after = _all_covered_board()
        after[2][3] = "flagged"
        state = _fake_chain_state()
        state["last_move"] = {"action": "flag", "row": 2, "col": 3,
                              "point": (112, 80),
                              "predicted": {"from": "covered",
                                            "to": "flagged"}}
        ok, reason = skills_games._verify_move_predicted(
            state, before, after)
        self.assertTrue(ok, reason)

    def test_focus_loss_halts_before_any_step(self):
        providers = _fake_turn_providers([make_frame(_all_covered_board())])
        providers["active_title"] = lambda: "Active window: Notepad"
        state = _fake_chain_state()
        kind, reason = skills_games._pre_turn_gate(
            state, providers,
            skills_games.GAME_PROFILES["minesweeper-classic"])
        self.assertEqual(kind, "halt")
        self.assertIn("lost focus", reason)


# ------------------------------------------------------------------
# Phase 9b — GAME_PROFILES data shape + allowlist (plan §5a).
# ------------------------------------------------------------------

class TestGameProfiles(unittest.TestCase):
    def test_minesweeper_profile_validates_clean(self):
        problems = skills_games.validate_game_profiles()
        # Proof 4 added the second profile, Proof 5 the third:
        # all three must validate clean — a profile that does
        # not load can never play.
        self.assertEqual(problems, {"minesweeper-classic": [],
                                    "2048-browser": [],
                                    "solitaire-klondike": []})

    def test_profile_missing_tos_does_not_load(self):
        profile = dict(skills_games.GAME_PROFILES["minesweeper-classic"])
        profile["allowlist"] = dict(profile["allowlist"])
        profile["allowlist"]["tos_checked"] = False
        errors = skills_games._validate_profile(profile)
        self.assertTrue(errors)
        self.assertTrue(any("ToS check" in e for e in errors))

    def test_profile_missing_mandatory_field_does_not_load(self):
        profile = dict(skills_games.GAME_PROFILES["minesweeper-classic"])
        del profile["moves"]
        errors = skills_games._validate_profile(profile)
        self.assertTrue(errors)
        self.assertTrue(any("moves" in e for e in errors))

    def test_unknown_profile_lookup_is_an_error(self):
        profile, error = skills_games._get_profile("no-such-game")
        self.assertIsNone(profile)
        self.assertIn("no-such-game", error)

    def test_non_approved_game_is_refused_by_name(self):
        # "play solitaire" is NOT here any more — Proof 5 gave
        # Classic Klondike an approved profile, so it starts a
        # session; Spider Solitaire stays refused (a different
        # game with no profile).
        for text in ("play chess", "play a game of Minecraft",
                     "play spider solitaire", "play Fortnite"):
            parsed = skills_games.matches_game_play_command(text)
            self.assertIsNotNone(parsed, text)
            self.assertEqual(parsed["action"], "refuse", text)
            self.assertIn(parsed["game"], text.lower())

    def test_refused_mode_is_refused_before_start(self):
        parsed = skills_games.matches_game_play_command(
            "play Minesweeper daily challenge")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["action"], "refuse")
        self.assertIn("Daily Challenge", parsed["reason"])

    def test_play_minesweeper_starts_and_play_music_falls_through(self):
        parsed = skills_games.matches_game_play_command(
            "play Minesweeper")
        self.assertEqual(parsed, {"action": "start",
                                  "game": "minesweeper-classic",
                                  "reason": ""})
        self.assertIsNone(
            skills_games.matches_game_play_command("play music"))
        self.assertIsNone(
            skills_games.matches_game_play_command("play the radio"))

    def test_stop_and_status_commands(self):
        self.assertEqual(
            skills_games.matches_game_play_command("stop playing"),
            {"action": "stop", "game": "minesweeper-classic",
             "reason": ""})
        self.assertEqual(
            skills_games.matches_game_play_command("how's the game going"),
            {"action": "status", "game": "minesweeper-classic",
             "reason": ""})


# ------------------------------------------------------------------
# Phase 9b — the thin play_game tool (plan §4g).
# ------------------------------------------------------------------

class TestPlayGameThinTool(unittest.TestCase):
    def test_status_with_no_session(self):
        self.assertFalse(skills_games.game_session_active())
        line = skills_games.play_game("status")
        self.assertIn("No game session is running", line)

    def test_stop_with_no_session(self):
        line = skills_games.play_game("stop")
        self.assertIn("No game session is running", line)

    def test_unknown_action_is_refused(self):
        line = skills_games.play_game("pause")
        self.assertIn("don't know the action 'pause'", line)
        self.assertIn("start, stop, status", line)

    def test_start_without_a_game_window_refuses_honestly(self):
        # Headless lab: no Minesweeper window exists, so the
        # start refuses at the window pre-flight — never a
        # session that clicks blind.
        line = skills_games.play_game("start")
        self.assertIn("can't start", line.lower())
        self.assertFalse(skills_games.game_session_active())


if __name__ == "__main__":
    unittest.main()
