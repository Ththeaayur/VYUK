"""Proof 5 — Solitaire (Classic Klondike), first live drag test,
headless end-to-end (plan §5b).

The LIVE proof can only happen on the user's real Windows PC with
Microsoft Solitaire Collection open in Classic Klondike, which this
Linux lab does not have: the Collection is Windows-only, and there
is no card reader for real card art in this tree at all (plan §12,
Proof 5) — rank/suit recognition on small card art is the deferred
hard part. So this file proves the composition end-to-end against
a SIMULATED Solitaire board — and says so in every test name and
docstring. What is simulated: the board (a fake ``solitaire_read``
returns the structured board in the exact shape a real reader
must return, with the card screen points beside it) and the drag
(a fake executor applies ``drag_mouse`` calls to a simulated
board with the real Klondike rules). What is REAL: every line of
9a/9b/Proof-5 code in between — ``solitaire_parse_board``
validating the board, ``solitaire_best_move`` deciding,
``live_chain`` running observe -> decide -> drag -> verify, the
session driver, the drag rule (a dropped drag halts, never a
second blind drag), the caps, the stop flag, the ledger. A test
that passes here proves the drag hand composes and the profile is
generic (the SAME live_chain as Minesweeper and 2048, a third
profile, no chain change); it does NOT prove a real drag lands
on the real app, or that real card art reads — those are the
field check (§7), still owed, and the autonomous live proof is
BLOCKED on the card reader (the production read refuses honestly
— see ``test_no_card_reader_refuses_honestly``).

The Klondike rules have ONE definition
(``solitaire_apply_move``): the simulated game enacts them and
the driver's verify predicts with them. That sharing is honest
only because the rules are pinned independently by hand-computed
unit tests below (tableau/foundation legality, stack drags,
King-to-empty, illegal cases, the flip wildcard) — if the
definition were wrong, those tests fail, and the real game is
the arbiter at the field check.

Face-down cards are hidden state: the simulated game's true deck
keeps them, the chain only ever sees them masked (rank/suit
None), and a move that uncovers one learns its identity from the
next OBSERVE, never from a prediction (the verify step matches
the flipped slot as a wildcard).

- full game: the chain wins a crafted 16-drag game (foundations
  at 9, four tableau stacks feeding them in rank order) with
  per-stage timings recorded and the p95 checked against the §4e
  budget (<= 1,000 ms/move, including the 250 ms drag settle).
- sequence: waste -> foundation, then a tableau drag that
  uncovers a face-down card (the flip is re-observed), then two
  stack drags in a row, each verified.
- illegal drag: a red-on-red temptation is refused before acting
  (the decide builds no drag, and the drag-step builder refuses
  a forced illegal drag with no tool call).
- dropped drag: a drag the game ignores is caught by verify
  (nothing changed) and halts after exactly ONE drag call — never
  a second blind drag.
- stop word mid-session: no further input is sent after
  "stop playing solitaire".
- unreadable board mid-session: a card that cannot be read
  halts the chain.
- caps: the move cap ends the session honestly; the time-cap
  gate is pinned at the gate level.
- draw / redeal: the stock draw and the one-redeal-per-cycle
  guard, verified by re-observe.
- never a pixel: the Solitaire session makes zero screen grabs —
  the structured read is the only reader and drag_mouse the
  only drag act (plus click_anywhere for the stock).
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
    solitaire_apply_move,
    solitaire_best_move,
    solitaire_board_status,
    solitaire_boards_match,
    solitaire_can_place_on_foundation,
    solitaire_can_place_on_tableau,
    solitaire_card_label,
    solitaire_describe_board,
    solitaire_legal_moves,
    solitaire_parse_board,
)

RECT = (0, 0, 800, 600)


def card(rank, suit):
    """A face-up card."""
    return {"rank": rank, "suit": suit, "face_up": True}


def hidden():
    """A face-down card as the CHAIN sees it: no rank, no suit.
    The simulated game's true identity for it lives in the
    sim's truth table, never in the board the chain reads."""
    return {"rank": None, "suit": None, "face_up": False}


def layout_points(board):
    """Card screen points for a simulated board, in the exact
    shape a real reader must return beside the board: tableau
    pile ``i`` at x = 100 + i*90, cards stacked 28 px apart
    from y = 200; the waste and stock top-left; one foundation
    per suit top-right."""
    points = {}
    for index, pile in enumerate(board["tableau"]):
        for position in range(len(pile)):
            points[f"tableau:{index}:{position}"] = (
                100 + index * 90, 200 + position * 28)
        points[f"tableau:{index}:empty"] = (100 + index * 90, 200)
        if pile:
            points[f"tableau:{index}:top"] = (
                100 + index * 90, 200 + (len(pile) - 1) * 28)
    points["waste"] = (60, 100)
    points["stock"] = (20, 100)
    for order, suit in enumerate("HDCS"):
        points[f"foundation:{suit}"] = (400 + order * 90, 100)
    return points


def win_board():
    """A crafted winnable deal: every foundation at 9 (Ace..9),
    four tableau stacks whose top-first order feeds the
    foundations rank by rank (10s, then Jacks, then Queens,
    then Kings), two single 10s, one empty pile, empty stock
    and waste. 52 cards, 16 drags to the win. The decide
    step's lowest-rank-first rule is what makes this winnable:
    the 10 of diamonds must land before the Jack of diamonds,
    and the rank order guarantees it."""
    foundations = {suit: [card(rank, suit) for rank in range(1, 10)]
                   for suit in "HDCS"}
    tableau = [
        [card(13, "H"), card(12, "C"), card(11, "H"), card(10, "C")],
        [card(13, "D"), card(12, "S"), card(11, "D"), card(10, "S")],
        [card(13, "S"), card(12, "D"), card(11, "S")],
        [card(13, "C"), card(12, "H"), card(11, "C")],
        [card(10, "H")],
        [card(10, "D")],
        [],
    ]
    return {"tableau": tableau, "foundations": foundations,
            "stock": 0, "waste": []}


def sequence_board():
    """A short sequence board: waste 2 of hearts (foundation),
    tableau pile 1 holding a black 5 over a HIDDEN card, a red
    6, a black 7, a red 8. Four verified drags, then the game
    is over (the uncovered 3 of spades has nowhere to go)."""
    return {
        "tableau": [
            [hidden(), card(5, "C")],
            [card(6, "H")],
            [card(7, "S")],
            [card(8, "D")],
            [], [], [],
        ],
        "foundations": {"H": [card(1, "H")], "D": [], "C": [],
                        "S": []},
        "stock": 0,
        "waste": [card(2, "H")],
    }


class SimulatedSolitaire:
    """A Solitaire game as the chain's fake world: the board,
    the structured read, and the drag receiver.

    ``solitaire_read`` returns the masked board (face-down
    cards carry no identity) plus the card screen points, in
    the exact shape the production read must return.
    ``executor`` applies ``drag_mouse`` calls to the simulated
    board with the real Klondike rules (``solitaire_apply_move``)
    and fills a flipped card's identity from the sim's own
    truth table — the chain never sees that table. A stock
    click draws from the sim's true stock (or redeals the
    waste). The Collection window is simulated too: its title
    is "Solitaire", so the driver's focus check sees the game
    in front.
    """

    def __init__(self, board, *, stock_cards=(), truth=None,
                 drop_drags=0, corrupt_from=None,
                 block_first_act=False):
        self.board = copy.deepcopy(board)
        # The sim's true stock, top last: drawn in order.
        self.stock = [dict(c) for c in stock_cards]
        self.board["stock"] = len(self.stock)
        # (pile, index) -> (rank, suit) for face-down cards.
        self.truth = dict(truth or {})
        self.reads = 0
        self.calls = []  # ("drag_mouse", x1, y1, x2, y2) /
        # ("click_anywhere", target)
        self.captures = 0
        self.cursor_moves = 0
        self.cursor = (0, 0)
        self.integrity_checks = 0
        self.pid_lookups = 0
        self.fence_checks = 0
        self.drop_drags = drop_drags
        self.corrupt_from = corrupt_from
        self.block_first_act = block_first_act
        self.act_started = threading.Event()
        self.act_gate = threading.Event()
        self._points = layout_points(self.board)

    # -- the provider seams the driver calls ------------------

    def solitaire_read(self):
        self.reads += 1
        if (self.corrupt_from is not None
                and self.reads >= self.corrupt_from):
            # A card that cannot be read mid-session: the whole
            # board must fail, never half-read.
            return {"ok": False,
                    "reason": ("a card in tableau pile 2 could not "
                               "be read — the board is unreadable.")}
        self._points = layout_points(self.board)
        return {"ok": True, "board": copy.deepcopy(self.board),
                "points": dict(self._points)}

    def _location_for_point(self, point):
        for key, value in self._points.items():
            if tuple(value) == tuple(point):
                return key
        return None

    def executor(self, tool, args):
        if tool == "drag_mouse":
            return self._drag(args)
        if tool == "click_anywhere":
            return self._stock_click(args)
        raise ValueError(
            f"simulated executor got tool {tool!r} — the Solitaire "
            "act is a drag_mouse drag or a click_anywhere stock "
            "click")

    def _drag(self, args):
        start = (int(args["x1"]), int(args["y1"]))
        end = (int(args["x2"]), int(args["y2"]))
        self.calls.append(("drag_mouse", *start, *end))
        if self.block_first_act and len(self.calls) == 1:
            # Park the session thread inside the first drag so
            # the test can say "stop playing solitaire"
            # mid-session and then release it — the stop must
            # halt the loop with no further input sent.
            self.act_started.set()
            self.act_gate.wait(timeout=30)
        self.cursor = end
        if len([c for c in self.calls if c[0] == "drag_mouse"]) \
                <= self.drop_drags:
            # The game ignored the drag: the board does not
            # change at all. The verify step must catch this —
            # the chain halts after exactly this one drag, never
            # a second blind drag.
            return {"ok": True, "result": "done"}
        from_key = self._location_for_point(start)
        to_key = self._location_for_point(end)
        if from_key is None or to_key is None:
            raise ValueError(
                f"simulated drag went to an unknown point: "
                f"{start} -> {end} — the decide step must only "
                "drag between points the read returned")
        move = {"kind": "drag",
                "from": self._move_location(from_key, "from"),
                "to": self._move_location(to_key, "to")}
        before = copy.deepcopy(self.board)
        new = solitaire_apply_move(self.board, move)
        if new is None:
            raise ValueError(
                f"simulated executor got an illegal drag {move} — "
                "the decide step must never build one")
        # Fill the flipped card's identity from the sim's truth
        # table (the chain's board keeps the wildcard; only the
        # sim knows what flipped).
        if move["from"][0] == "tableau":
            pile_index = move["from"][1]
            left = new["tableau"][pile_index]
            if left and left[-1].get("face_up") \
                    and left[-1].get("rank") is None:
                truth = self.truth.pop((pile_index, len(left) - 1),
                                       None)
                if truth is None:
                    raise ValueError(
                        "simulated flip has no true card — the test "
                        "board owes a truth entry for every "
                        "face-down card")
                left[-1]["rank"], left[-1]["suit"] = truth
        self.board = new
        return {"ok": True, "result": "done"}

    def _move_location(self, key, side):
        if key == "waste":
            return ("waste",)
        if key.startswith("foundation:"):
            return ("foundation", key.split(":", 1)[1])
        if key.startswith("tableau:"):
            bits = key.split(":")
            if side == "from":
                return ("tableau", int(bits[1]), int(bits[2]))
            return ("tableau", int(bits[1]))
        raise ValueError(f"unknown point key {key!r}")

    def _stock_click(self, args):
        target = args.get("target")
        self.calls.append(("click_anywhere", target))
        self.cursor = tuple(int(v) for v in target.split(","))
        if self.block_first_act and len(self.calls) == 1:
            self.act_started.set()
            self.act_gate.wait(timeout=30)
        if tuple(self.cursor) != self._points["stock"]:
            raise ValueError(
                f"simulated stock click went to {self.cursor}, not "
                "the stock point — the decide step must only click "
                "the stock")
        if self.board["stock"] > 0:
            drawn = self.stock.pop()
            self.board["stock"] -= 1
            self.board["waste"].append(
                {"rank": drawn["rank"], "suit": drawn["suit"],
                 "face_up": True})
        elif self.board["waste"]:
            # Redeal: the waste turns over into a new stock.
            self.stock = [{"rank": c["rank"], "suit": c["suit"],
                           "face_up": False}
                          for c in reversed(self.board["waste"])]
            self.board["stock"] = len(self.stock)
            self.board["waste"] = []
        else:
            raise ValueError(
                "simulated executor got a stock click with an "
                "empty stock and an empty waste — the decide step "
                "must never build one")
        return {"ok": True, "result": "done"}

    def providers(self):
        return {
            # The Solitaire session must never grab the screen:
            # the structured read is the only reader. A capture
            # call is a test failure, not a fallback.
            "capture": self._forbidden_capture,
            "capture_block": lambda: None,
            "solitaire_read": self.solitaire_read,
            "find_window": lambda profile: {
                "ok": True, "rect": RECT, "pid": 1234,
                "title": "Solitaire"},
            "active_title": lambda: "Solitaire",
            "cursor_pos": lambda: self.cursor,
            "move_cursor": self._count_cursor_move,
            "integrity": self._count_integrity,
            "find_pid": self._count_pid_lookup,
            "fence": self._count_fence,
            "executor": self.executor,
            "available_tools": lambda: ["drag_mouse",
                                        "click_anywhere"],
            "clock": time.monotonic,
        }

    def _forbidden_capture(self, rect):
        self.captures += 1
        raise AssertionError(
            "the Solitaire session grabbed the screen — the "
            "structured read is the only reader for this profile")

    def _count_cursor_move(self, x, y):
        self.cursor_moves += 1
        self.cursor = (int(x), int(y))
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
    dir, the global session slot and the Solitaire profile are
    restored afterwards, and a still-running thread is stopped
    rather than left behind for the next test."""

    def setUp(self):
        super().setUp()
        self._tmpdir = tempfile.mkdtemp(prefix="vyuk-proof-5-")
        self._real_session_dir = skills_games._session_dir
        tmp = Path(self._tmpdir)
        skills_games._session_dir = lambda: tmp
        self._real_state = skills_games._SESSION.get("state")
        self._real_summary = skills_games._SESSION.get("last_summary")
        profile = skills_games.GAME_PROFILES["solitaire-klondike"]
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
            profile = skills_games.GAME_PROFILES["solitaire-klondike"]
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

    def _start(self, sim):
        return skills_games.start_game_session(
            "solitaire-klondike", providers=sim.providers())


def _p95(values):
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = max(0, min(len(ordered) - 1,
                       int(0.95 * len(ordered))))
    return float(ordered[index])


class TestProof5FullGame(_ProofSessionMixin, unittest.TestCase):
    def test_full_game_won_by_voice_alone_shape(self):
        # The voice command, exactly as spoken: "play Solitaire"
        # parses to the start action for the Solitaire profile,
        # and the session is started through the thin play_game
        # tool — the same path the voice loop calls. No mouse,
        # keyboard, or help touches the simulated game at any
        # point: the only input is the chain's own executor.
        parsed = skills_games.matches_game_play_command(
            "play Solitaire")
        self.assertEqual(parsed, {"action": "start",
                                  "game": "solitaire-klondike",
                                  "reason": ""})
        sim = SimulatedSolitaire(win_board())
        line = self._start(sim)
        self.assertIn("Starting Microsoft Solitaire Collection "
                      "(Klondike)", line)
        self.assertTrue(self._wait_until_done(timeout=120),
                        "the simulated game did not finish in 120 s")
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "won", ledger)
        # The crafted deal wins in exactly 16 verified drags
        # (four 10s, four Jacks, four Queens, four Kings).
        self.assertEqual(ledger["moves_played"], 16, ledger)
        self.assertEqual(len(ledger["moves"]), 16)
        self.assertTrue(all(m["verified"] for m in ledger["moves"]))
        # Every move is a drag through drag_mouse, with its
        # from/to recorded — no click tool anywhere on the win
        # path (the stock is empty).
        self.assertEqual(len(sim.calls), 16)
        for call, move in zip(sim.calls, ledger["moves"]):
            self.assertEqual(call[0], "drag_mouse")
            self.assertEqual(move["action"], "drag")
            self.assertTrue(move["cards"])
        # The first drag is the 10 of clubs, tableau pile 1,
        # to the clubs foundation — the lowest rank goes first.
        self.assertEqual(ledger["moves"][0]["from"],
                         ["tableau", 0, 3])
        self.assertEqual(ledger["moves"][0]["to"],
                         ["foundation", "C"])
        self.assertEqual(ledger["moves"][0]["cards"], ["10C"])
        # The transcript is the per-step evidence: observe →
        # decide → act → verify for every turn, all verified.
        kinds = [e["kind"] for e in ledger["transcript"]]
        self.assertEqual(len(kinds), 16 * 4)
        for turn in range(16):
            self.assertEqual(kinds[turn * 4:(turn + 1) * 4],
                             ["read", "decide", "tool", "read"])
        self.assertTrue(all(e["verified"]
                            for e in ledger["transcript"]))
        # Never a pixel, never a UIPI failure: the structured
        # read is the only reader, the UIPI pre-flight ran
        # once at start, and the cursor probe ran once.
        self.assertEqual(sim.captures, 0)
        self.assertEqual(sim.integrity_checks, 1)
        self.assertEqual(sim.pid_lookups, 0)
        self.assertEqual(sim.cursor_moves, 1)
        # Both drag endpoints are fenced, every drag.
        self.assertEqual(sim.fence_checks, 16 * 2)
        # No pixels anywhere in the ledger: moves, timings,
        # transcript only.
        ledger_text = json.dumps(ledger)
        self.assertNotIn("frame", ledger_text)
        self.assertNotIn("pixels", ledger_text)
        self.assertNotIn("base64", ledger_text)

    def test_full_game_timings_meet_the_budget(self):
        sim = SimulatedSolitaire(win_board())
        self._start(sim)
        self.assertTrue(self._wait_until_done(timeout=120))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "won", ledger)
        timings = ledger["timings"]
        self.assertEqual(len(timings), 16)
        for entry in timings:
            for key in ("capture_ms", "parse_ms", "decide_ms",
                        "act_ms", "verify_ms", "total_ms"):
                self.assertIn(key, entry)
                self.assertGreaterEqual(entry[key], 0.0)
        totals = [t["total_ms"] for t in timings]
        p50 = statistics.median(totals)
        p95 = _p95(totals)
        # §4e budget: <= 1,000 ms/move (p95), broken out per
        # stage. The total carries the 250 ms drag settle
        # (the card-animation wait before the verify read), so
        # the headless p50 sits near 250 ms — the settle is
        # measured, not assumed, and the real PC's number is
        # still owed.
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
        print(f"\n[Proof 5 headless] won in {len(timings)} drags: "
              f"total p50 {p50:.1f} ms, p95 {p95:.1f} ms "
              f"(budget 1,000 ms, incl. 250 ms drag settle); "
              f"slowest move {max(totals):.1f} ms")


class TestProof5Sequence(_ProofSessionMixin, unittest.TestCase):
    def test_sequence_of_verified_drags_with_uncover(self):
        # Waste 2 of hearts to the foundation, then the black 5
        # onto the red 6 (uncovering the hidden card), then the
        # [6, 5] stack onto the black 7, then the [7, 6, 5]
        # stack onto the red 8 — four verified drags in a row,
        # then the game is over (the uncovered 3 of spades has
        # nowhere to go). The hidden card's true identity is
        # the 3 of spades, known only to the sim.
        sim = SimulatedSolitaire(sequence_board(),
                                 truth={(0, 0): (3, "S")})
        self._start(sim)
        self.assertTrue(self._wait_until_done(timeout=120))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "lost", ledger)
        self.assertEqual(ledger["moves_played"], 4, ledger)
        self.assertEqual(len(sim.calls), 4)
        self.assertTrue(all(c[0] == "drag_mouse" for c in sim.calls))
        self.assertTrue(all(m["verified"] for m in ledger["moves"]))
        # The second drag is the uncovering one: it moves one
        # card and exposes a face-down card underneath.
        second = ledger["moves"][1]
        self.assertEqual(second["cards"], ["5C"])
        # The flip was re-observed, not assumed: the sim's own
        # board shows the 3 of spades face-up where the hidden
        # card was, and the chain's verify accepted it — a
        # verify that demanded the old face-down state would
        # have halted the session instead of banking the move.
        self.assertEqual(sim.board["tableau"][0],
                         [card(3, "S")])
        # The third drag moves a two-card stack, the fourth a
        # three-card stack — drags carry stacks, not just
        # single cards.
        self.assertEqual(ledger["moves"][2]["cards"],
                         ["6H", "5C"])
        self.assertEqual(ledger["moves"][3]["cards"],
                         ["7S", "6H", "5C"])

    def test_stock_draw_then_foundation_drag(self):
        # No drag is available, so the chain draws from the
        # stock — and the drawn 2 of hearts then drags to the
        # foundation. Two verified moves: one stock click, one
        # drag. The drawn card's identity comes from the
        # re-observe, never from a prediction.
        board = {"tableau": [[], [], [], [], [], [], []],
                 "foundations": {"H": [card(1, "H")], "D": [],
                                 "C": [], "S": []},
                 "stock": 1, "waste": []}
        sim = SimulatedSolitaire(board,
                                 stock_cards=[card(2, "H")])
        self._start(sim)
        self.assertTrue(self._wait_until_done(timeout=120))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "lost", ledger)
        self.assertEqual(ledger["moves_played"], 2, ledger)
        self.assertEqual(sim.calls[0][0], "click_anywhere")
        self.assertEqual(sim.calls[1][0], "drag_mouse")
        self.assertEqual(ledger["moves"][0]["action"], "draw")
        self.assertEqual(ledger["moves"][1]["action"], "drag")
        self.assertTrue(all(m["verified"] for m in ledger["moves"]))

    def test_redeal_guard_ends_a_dead_game(self):
        # Stock empty, waste holding an unplayable 2 of clubs:
        # the chain redeals once, draws the same card, and then
        # — instead of looping draw -> redeal forever — ends
        # the game as lost. Two verified moves, then a
        # completion, not a halt and not a cap.
        board = {"tableau": [[], [], [], [], [], [], []],
                 "foundations": {"H": [], "D": [], "C": [], "S": []},
                 "stock": 0, "waste": [card(2, "C")]}
        sim = SimulatedSolitaire(board)
        self._start(sim)
        self.assertTrue(self._wait_until_done(timeout=120))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "lost", ledger)
        self.assertEqual(ledger["moves_played"], 2, ledger)
        self.assertEqual(ledger["moves"][0]["action"], "redeal")
        self.assertEqual(ledger["moves"][1]["action"], "draw")
        self.assertEqual(len(sim.calls), 2)


class TestProof5Halts(_ProofSessionMixin, unittest.TestCase):
    def test_illegal_drag_is_refused_before_acting(self):
        # The tempting move is illegal: the 5 of hearts is red,
        # and the only tableau top it could land on is the red 6
        # of hearts — red on red cannot be placed. The decide
        # step builds no drag at all, the session ends as a loss
        # (no legal move of any kind: no drag, no draw, no
        # redeal — the waste is empty and the stock is empty),
        # and zero inputs of any kind were sent.
        board = {"tableau": [[card(6, "H")], [card(5, "H")], [],
                             [], [], [], []],
                 "foundations": {"H": [], "D": [], "C": [], "S": []},
                 "stock": 0, "waste": []}
        sim = SimulatedSolitaire(board)
        self._start(sim)
        self.assertTrue(self._wait_until_done(timeout=120))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "lost", ledger)
        self.assertEqual(ledger["moves_played"], 0, ledger)
        self.assertEqual(len(sim.calls), 0)

    def test_drag_step_builder_refuses_a_forced_illegal_drag(self):
        # Defence in depth: even if a caller hands the builder
        # an illegal drag directly, it refuses with a halt and
        # no tool call is ever built.
        board = {"tableau": [[card(6, "H")], [], [], [], [], [], []],
                 "foundations": {"H": [], "D": [], "C": [], "S": []},
                 "stock": 0, "waste": [card(5, "H")]}
        profile = skills_games.GAME_PROFILES["solitaire-klondike"]
        sim = SimulatedSolitaire(board)
        providers = sim.providers()
        state = skills_games._new_chain_state(
            profile, {"ok": True, "rect": RECT, "pid": 1234,
                      "title": "Solitaire"}, "drag-test-5")
        state["board_rect"] = RECT
        state["observe"] = {"board": copy.deepcopy(board)}
        state["card_points"] = layout_points(board)
        move = {"kind": "drag", "from": ("waste",),
                "to": ("tableau", 0), "cards": ["5H"],
                "uncovers": False, "reason": "forced illegal drag"}
        step = skills_games._build_solitaire_drag_step(
            state, providers, move)
        self.assertIn("halt", step)
        self.assertIn("not legal", step["halt"])
        self.assertEqual(len(sim.calls), 0)

    def test_dropped_drag_halts_after_exactly_one_drag(self):
        # The game ignores every drag: the first drag changes
        # nothing, the verify step catches "nothing changed",
        # and the chain halts having claimed no move — exactly
        # ONE drag sent, never a second blind drag.
        sim = SimulatedSolitaire(sequence_board(),
                                 truth={(0, 0): (3, "S")},
                                 drop_drags=10000)
        self._start(sim)
        self.assertTrue(self._wait_until_done(timeout=120))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "halted", ledger)
        self.assertEqual(ledger["moves_played"], 0, ledger)
        self.assertEqual(len(sim.calls), 1)
        self.assertEqual(sim.calls[0][0], "drag_mouse")
        self.assertIn("did not move", ledger["halt_reason"] or "")

    def test_stop_word_mid_session_halts_the_loop(self):
        # The voice stop path: "stop playing solitaire" parses
        # to the stop action, and play_game("stop") is what the
        # voice loop calls.
        self.assertEqual(
            skills_games.matches_game_play_command(
                "stop playing solitaire"),
            {"action": "stop", "game": "solitaire-klondike",
             "reason": ""})
        sim = SimulatedSolitaire(win_board(), block_first_act=True)
        self._start(sim)
        self.assertTrue(sim.act_started.wait(timeout=10),
                        "the session never reached its first drag")
        self.assertTrue(skills_games.game_session_active())
        line = skills_games.play_game("stop")
        self.assertIn("Stopping Microsoft Solitaire Collection "
                      "(Klondike)", line)
        sim.act_gate.set()
        self.assertTrue(self._wait_until_done(timeout=10))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "halted", ledger)
        self.assertIn("stopped by the user",
                      ledger["halt_reason"] or "")
        # No further input was sent after the stop: exactly
        # the one in-flight drag, and the in-flight move was
        # never counted as verified — the chain halted before
        # its verify step, so it claims nothing it did not
        # re-read.
        self.assertEqual(len(sim.calls), 1)
        self.assertEqual(ledger["moves_played"], 0, ledger)

    def test_unreadable_board_mid_session_halts(self):
        # The board reads clean for the first turn, then a card
        # cannot be read: the chain halts at the next observe,
        # with the one verified move banked and no further drag
        # sent.
        sim = SimulatedSolitaire(sequence_board(),
                                 truth={(0, 0): (3, "S")},
                                 corrupt_from=5)
        self._start(sim)
        self.assertTrue(self._wait_until_done(timeout=120))
        ledger = self._read_ledger()
        self.assertEqual(ledger["outcome"], "halted", ledger)
        self.assertEqual(ledger["moves_played"], 1, ledger)
        self.assertEqual(len(sim.calls), 2)
        self.assertIn("board_ok", ledger["halt_reason"] or "")
        reads = [e for e in ledger["transcript"]
                 if e["kind"] == "read"]
        self.assertTrue(reads)
        self.assertFalse(reads[-1]["verified"])
        self.assertIn("board_ok", reads[-1]["reason"])

    def test_no_card_reader_refuses_honestly(self):
        # The production read (Wave 4f, W-07, owner decision D-07):
        # the vision reader exists now, so the refusal is about
        # the window, not the reader — on this Linux box there is
        # no window lister (PyWinCtl unavailable), so the read
        # refuses with the reason named, and a session started
        # with the default provider refuses at the start rather
        # than play on a guessed board. The live proof on real
        # Windows is the field check (§7), still owed.
        result = skills_games._default_solitaire_read()
        self.assertFalse(result["ok"])
        self.assertIn("couldn't list the open windows",
                      result["reason"])
        sim = SimulatedSolitaire(sequence_board(),
                                 truth={(0, 0): (3, "S")})
        providers = sim.providers()
        providers["solitaire_read"] = (
            skills_games._default_solitaire_read)
        line = skills_games.start_game_session(
            "solitaire-klondike", providers=providers)
        self.assertIn("I can't start the game", line)
        self.assertIn("couldn't list the open windows", line)
        self.assertFalse(skills_games.game_session_active())


class TestProof5Caps(_ProofSessionMixin, unittest.TestCase):
    def test_move_cap_trips_honestly(self):
        profile = skills_games.GAME_PROFILES["solitaire-klondike"]
        profile["caps"] = {"max_moves": 3, "max_minutes": 30,
                           "max_sessions": 1}
        sim = SimulatedSolitaire(win_board())
        self._start(sim)
        self.assertTrue(self._wait_until_done(timeout=120))
        ledger = self._read_ledger()
        # A cap is an ending with a summary, not an error:
        # exactly 3 verified drags, then the session ends.
        self.assertEqual(ledger["outcome"], "ended", ledger)
        self.assertEqual(ledger["moves_played"], 3, ledger)
        self.assertEqual(len(sim.calls), 3)
        self.assertIn("move cap reached (3 moves)",
                      ledger["halt_reason"] or "")

    def test_time_cap_gate_ends_the_session(self):
        # The time cap cannot wait 30 minutes in a test, so
        # it is pinned at the gate: a session started long
        # ago ends on the cap before any step is built.
        profile = skills_games.GAME_PROFILES["solitaire-klondike"]
        sim = SimulatedSolitaire(win_board())
        state = skills_games._new_chain_state(
            profile, {"ok": True, "rect": RECT, "pid": 1234,
                      "title": "Solitaire"}, "cap-test-5")
        state["started_at_monotonic"] = time.monotonic() - 2000
        kind, reason = skills_games._pre_turn_gate(
            state, sim.providers(), profile)
        self.assertEqual(kind, "end")
        self.assertIn("time cap reached (30 minutes)", reason)


class TestSolitaireRules(unittest.TestCase):
    """The Klondike rules, pinned by hand-computed cases: the
    one definition the simulated game enacts and the driver's
    verify predicts with. If this definition were wrong, the
    real game — not the chain — would catch it at the field
    check, so these cases are the proof the definition is the
    real Klondike rule."""

    def test_tableau_placement_rules(self):
        self.assertTrue(solitaire_can_place_on_tableau(
            card(5, "C"), card(6, "H")))
        self.assertFalse(solitaire_can_place_on_tableau(
            card(5, "H"), card(6, "H")))  # red on red
        self.assertFalse(solitaire_can_place_on_tableau(
            card(5, "C"), card(7, "H")))  # not one below
        self.assertFalse(solitaire_can_place_on_tableau(
            card(5, "C"), card(6, "C")))  # black on black
        self.assertTrue(solitaire_can_place_on_tableau(
            card(13, "S"), None))  # King to an empty pile
        self.assertFalse(solitaire_can_place_on_tableau(
            card(12, "S"), None))  # Queen to an empty pile: no
        self.assertFalse(solitaire_can_place_on_tableau(
            hidden(), card(6, "H")))  # hidden card never moves

    def test_foundation_placement_rules(self):
        self.assertTrue(solitaire_can_place_on_foundation(
            card(1, "H"), None))
        self.assertFalse(solitaire_can_place_on_foundation(
            card(2, "H"), None))
        self.assertTrue(solitaire_can_place_on_foundation(
            card(2, "H"), card(1, "H")))
        self.assertFalse(solitaire_can_place_on_foundation(
            card(2, "S"), card(1, "H")))  # wrong suit
        self.assertFalse(solitaire_can_place_on_foundation(
            card(3, "H"), card(1, "H")))  # not one above
        self.assertFalse(solitaire_can_place_on_foundation(
            hidden(), None))

    def test_parse_accepts_a_valid_board(self):
        self.assertTrue(solitaire_parse_board(win_board())["ok"])
        self.assertTrue(
            solitaire_parse_board(sequence_board())["ok"])

    def test_parse_refuses_a_face_down_card_with_an_identity(self):
        board = sequence_board()
        board["tableau"][0][0] = card(3, "S")
        board["tableau"][0][0]["face_up"] = False
        parsed = solitaire_parse_board(board)
        self.assertFalse(parsed["ok"])
        self.assertIn("hidden", parsed["reason"])

    def test_parse_refuses_duplicates_and_bad_shapes(self):
        board = sequence_board()
        board["waste"] = [card(2, "H"), card(2, "H")]
        self.assertFalse(solitaire_parse_board(board)["ok"])
        board = sequence_board()
        board["tableau"] = board["tableau"][:6]
        self.assertFalse(solitaire_parse_board(board)["ok"])
        board = sequence_board()
        board["foundations"]["H"] = [card(1, "H"), card(3, "H")]
        self.assertFalse(solitaire_parse_board(board)["ok"])
        board = sequence_board()
        board["tableau"][1] = [card(6, "H"), card(6, "H")]
        self.assertFalse(solitaire_parse_board(board)["ok"])
        board = sequence_board()
        board["tableau"][0] = [card(5, "C"), hidden()]
        self.assertFalse(solitaire_parse_board(board)["ok"])

    def test_apply_stack_drag_flips_with_wildcard(self):
        board = sequence_board()
        move = solitaire_best_move(board)
        # First move: waste 2 of hearts to the foundation.
        self.assertEqual(move["kind"], "drag")
        self.assertEqual(move["from"], ("waste",))
        after = solitaire_apply_move(board, move)
        self.assertEqual(after["foundations"]["H"],
                         [card(1, "H"), card(2, "H")])
        self.assertEqual(after["waste"], [])
        # Second move: the black 5 onto the red 6, uncovering.
        move = solitaire_best_move(after)
        self.assertTrue(move["uncovers"])
        flipped = solitaire_apply_move(after, move)
        self.assertEqual(flipped["tableau"][1],
                         [card(6, "H"), card(5, "C")])
        # The flipped card is the wildcard: face-up, no
        # identity — the next observe fills it in, never the
        # prediction.
        self.assertEqual(flipped["tableau"][0],
                         [{"rank": None, "suit": None,
                           "face_up": True}])

    def test_apply_refuses_illegal_drags(self):
        board = {"tableau": [[card(6, "H")], [], [], [], [], [], []],
                 "foundations": {"H": [], "D": [], "C": [], "S": []},
                 "stock": 0, "waste": [card(5, "H")]}
        self.assertIsNone(solitaire_apply_move(
            board, {"kind": "drag", "from": ("waste",),
                    "to": ("tableau", 0)}))
        self.assertIsNone(solitaire_apply_move(
            board, {"kind": "draw"}))

    def test_boards_match_wildcard(self):
        before = sequence_board()
        move = solitaire_best_move(before)
        after = solitaire_apply_move(before, move)
        move2 = solitaire_best_move(after)
        predicted = solitaire_apply_move(after, move2)
        # The predicted flip is a wildcard: any face-up card in
        # that slot matches.
        actual = copy.deepcopy(predicted)
        actual["tableau"][0][0] = card(3, "S")
        self.assertTrue(solitaire_boards_match(predicted, actual))
        # …but a card anywhere else that differs does not.
        actual["tableau"][0][0] = card(3, "S")
        actual["foundations"]["H"] = [card(1, "H"), card(2, "H"),
                                      card(3, "H")]
        self.assertFalse(solitaire_boards_match(predicted, actual))
        # …and a flip that did not happen does not match.
        actual = copy.deepcopy(predicted)
        actual["tableau"][0][0] = hidden()
        self.assertFalse(solitaire_boards_match(predicted, actual))

    def test_best_move_prefers_foundation_lowest_rank_first(self):
        # Both 10s are playable: the lowest rank goes first,
        # and a Jack waits for its 10 — that order is what
        # keeps the win board winnable.
        board = win_board()
        move = solitaire_best_move(board)
        self.assertEqual(move["cards"], ["10C"])
        self.assertEqual(move["to"], ("foundation", "C"))

    def test_best_move_prefers_uncovering_then_draw_then_redeal(self):
        board = sequence_board()
        # Waste 2H first (foundation), then the uncovering 5C.
        self.assertEqual(solitaire_best_move(board)["cards"],
                         ["2H"])
        after = solitaire_apply_move(
            board, solitaire_best_move(board))
        move = solitaire_best_move(after)
        self.assertTrue(move["uncovers"])
        # No drag at all: draw from the stock.
        dead = {"tableau": [[], [], [], [], [], [], []],
                "foundations": {"H": [card(1, "H")], "D": [],
                                "C": [], "S": []},
                "stock": 1, "waste": []}
        self.assertEqual(solitaire_best_move(dead)["kind"], "draw")
        # Stock empty, waste full: redeal.
        dead["stock"] = 0
        dead["waste"] = [card(2, "C")]
        self.assertEqual(solitaire_best_move(dead)["kind"], "redeal")
        # Nothing at all: no move.
        dead["waste"] = []
        self.assertIsNone(solitaire_best_move(dead))

    def test_status_won_lost_playing(self):
        won = win_board()
        for suit in "HDCS":
            won["foundations"][suit] = [
                card(rank, suit) for rank in range(1, 14)]
        won["tableau"] = [[], [], [], [], [], [], []]
        self.assertEqual(solitaire_board_status(won), "won")
        lost = {"tableau": [[card(6, "H")], [card(5, "H")], [],
                            [], [], [], []],
                "foundations": {"H": [], "D": [], "C": [], "S": []},
                "stock": 0, "waste": []}
        self.assertEqual(solitaire_board_status(lost), "lost")
        self.assertEqual(solitaire_board_status(win_board()),
                         "playing")

    def test_describe_never_names_a_hidden_card(self):
        words = solitaire_describe_board(sequence_board())
        self.assertIn("1 face-down", words)
        self.assertNotIn("3S", words)
        self.assertIn("waste top 2H", words)

    def test_card_label(self):
        self.assertEqual(solitaire_card_label(card(1, "H")), "AH")
        self.assertEqual(solitaire_card_label(card(10, "C")), "10C")
        self.assertEqual(solitaire_card_label(card(12, "S")), "QS")
        self.assertEqual(solitaire_card_label(hidden()), "??")


class TestProof5Verify(unittest.TestCase):
    """``_verify_solitaire_move`` / ``_verify_solitaire_draw``
    at the unit level: the predicted change is the Klondike
    rule applied to the before board — anything else is
    unverified."""

    def _state_for_drag(self, before, move):
        profile = skills_games.GAME_PROFILES["solitaire-klondike"]
        state = skills_games._new_chain_state(
            profile, {"ok": True, "rect": RECT, "pid": 1234,
                      "title": "Solitaire"}, "verify-test-5")
        state["last_move"] = {
            "action": "drag", "from": list(move["from"]),
            "to": list(move["to"]),
            "cards": list(move.get("cards") or []),
        }
        return state

    def test_foundation_drag_verifies(self):
        before = win_board()
        move = solitaire_best_move(before)
        after = solitaire_apply_move(before, move)
        state = self._state_for_drag(before, move)
        ok, reason = skills_games._verify_solitaire_move(
            state, before, after)
        self.assertTrue(ok, reason)

    def test_drag_to_the_wrong_pile_fails(self):
        before = win_board()
        move = solitaire_best_move(before)
        after = solitaire_apply_move(before, move)
        # The 10 of clubs landed on the hearts foundation
        # instead — that is not the predicted change.
        after["foundations"]["H"].append(after["foundations"]["C"].pop())
        state = self._state_for_drag(before, move)
        ok, reason = skills_games._verify_solitaire_move(
            state, before, after)
        self.assertFalse(ok)
        self.assertIn("didn't predict", reason)

    def test_unpredicted_extra_change_fails(self):
        before = win_board()
        move = solitaire_best_move(before)
        after = solitaire_apply_move(before, move)
        after["tableau"][6] = [card(2, "D")]
        state = self._state_for_drag(before, move)
        ok, reason = skills_games._verify_solitaire_move(
            state, before, after)
        self.assertFalse(ok)

    def test_draw_verifies_and_wrong_draw_fails(self):
        before = {"tableau": [[], [], [], [], [], [], []],
                  "foundations": {"H": [card(1, "H")], "D": [],
                                  "C": [], "S": []},
                  "stock": 1, "waste": []}
        after = copy.deepcopy(before)
        after["stock"] = 0
        after["waste"] = [card(2, "H")]
        profile = skills_games.GAME_PROFILES["solitaire-klondike"]
        state = skills_games._new_chain_state(
            profile, {"ok": True, "rect": RECT, "pid": 1234,
                      "title": "Solitaire"}, "verify-draw-5")
        state["last_move"] = {"action": "draw"}
        ok, reason = skills_games._verify_solitaire_draw(
            state, before, after)
        self.assertTrue(ok, reason)
        after["tableau"][0] = [card(5, "C")]
        ok, reason = skills_games._verify_solitaire_draw(
            state, before, after)
        self.assertFalse(ok)
        self.assertIn("tableau changed", reason)


class TestProof5ProfileAndRouting(unittest.TestCase):
    def test_all_three_profiles_validate(self):
        problems = skills_games.validate_game_profiles()
        self.assertEqual(problems, {"minesweeper-classic": [],
                                    "2048-browser": [],
                                    "solitaire-klondike": []})

    def test_play_solitaire_command_shapes(self):
        self.assertEqual(
            skills_games.matches_game_play_command("play solitaire"),
            {"action": "start", "game": "solitaire-klondike",
             "reason": ""})
        self.assertEqual(
            skills_games.matches_game_play_command(
                "play a game of solitaire"),
            {"action": "start", "game": "solitaire-klondike",
             "reason": ""})
        self.assertEqual(
            skills_games.matches_game_play_command("play klondike"),
            {"action": "start", "game": "solitaire-klondike",
             "reason": ""})
        self.assertEqual(
            skills_games.matches_game_play_command(
                "stop playing solitaire"),
            {"action": "stop", "game": "solitaire-klondike",
             "reason": ""})
        # Spider Solitaire is a different game with no profile.
        self.assertEqual(
            skills_games.matches_game_play_command(
                "play spider solitaire")["action"], "refuse")

    def test_play_solitaire_ranks_above_play_music(self):
        ranked = rank_tools_keyword(registry, "play solitaire")
        # The game-vs-music negative pair (ROUTE-01, widened
        # in Proof 5) pushes play_music out of the ranking for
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
