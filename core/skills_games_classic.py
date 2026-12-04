"""Classic games for the skills_games pack: tic-tac-toe and the
number-guessing game (the parlour games, as opposed to the word games
and the quiz).
"""

import random
import time

# INTENTIONAL: _finish, _load_games and _unknown_action moved to
# skills_games_helpers in this split (§2 P3(b)); the classic tools
# call them by bare name, so they are imported here.
from .skills_games_helpers import _finish, _load_games, _unknown_action


_TTT_LINES = ((0, 1, 2), (3, 4, 5), (6, 7, 8),
              (0, 3, 6), (1, 4, 7), (2, 5, 8),
              (0, 4, 8), (2, 4, 6))


def _winner(board) -> str | None:
    """'X' or 'O' when that mark has a line, 'draw' on a full board
    with no line, else None."""
    for a, b, c in _TTT_LINES:
        if board[a] and board[a] == board[b] == board[c]:
            return board[a]
    if all(board):
        return "draw"
    return None


def _nova_move(board, rng) -> int:
    """VYUK's reply move (the board index). Fixed heuristic: take a
    win when one is offered, block the human's win when threatened,
    else centre, then a random free corner, then a random free cell.
    Deliberately NOT minimax — VYUK plays to win but can be beaten."""
    for mark in ("O", "X"):  # win first, then block
        for i in range(9):
            if not board[i]:
                trial = list(board)
                trial[i] = mark
                if _winner(trial) == mark:
                    return i
    if not board[4]:
        return 4
    corners = [i for i in (0, 2, 6, 8) if not board[i]]
    if corners:
        return rng.choice(corners)
    free = [i for i in range(9) if not board[i]]
    return rng.choice(free)


def _render_board(board) -> str:
    cells = [board[i] if board[i] else str(i + 1) for i in range(9)]
    rows = [" {} | {} | {} ".format(*cells[r * 3:r * 3 + 3])
            for r in range(3)]
    return "\n---+---+---\n".join(rows)


def tic_tac_toe(action: str = "status", position: int = 0) -> str:
    """Play tic-tac-toe against VYUK: the user is X, VYUK is O."""
    action = str(action or "status").strip().lower()
    if action not in ("start", "move", "status", "quit"):
        return _unknown_action(action, "start, move, status, quit")
    games, note = _load_games()
    state = games.get("tic_tac_toe")

    if action == "start":
        replaced = state is not None and not state.get("over")
        games["tic_tac_toe"] = {"board": [""] * 9, "over": False}
        body = "New game of tic-tac-toe — you're X, I'm O. "
        if replaced:
            body += "I've scrapped the unfinished game we had going. "
        body += ("Call tic_tac_toe with action 'move' and a position "
                 "from 1 to 9.\n\n" + _render_board([""] * 9))
        return _finish(body, games, note, dirty=True)

    if action == "quit":
        if state is None:
            return _finish("No tic-tac-toe game is in progress.",
                           games, note, dirty=False)
        games.pop("tic_tac_toe", None)
        return _finish("Tic-tac-toe game scrapped. Start a new one "
                       "any time.", games, note, dirty=True)

    if state is None or not isinstance(state.get("board"), list) \
            or len(state.get("board", [])) != 9:
        return _finish("No tic-tac-toe game is in progress — start "
                       "one with action 'start'.", games, note,
                       dirty=False)

    board = state["board"]
    if action == "status":
        if state.get("over"):
            body = ("That tic-tac-toe game is finished. Final board:"
                    "\n\n" + _render_board(board) +
                    "\n\nStart a new game with action 'start'.")
        else:
            body = ("Tic-tac-toe in progress — you're X, I'm O. "
                    "Your move: pick an empty numbered square.\n\n"
                    + _render_board(board))
        return _finish(body, games, note, dirty=False)

    # action == "move"
    if state.get("over"):
        return _finish("That game is already finished:\n\n"
                       + _render_board(board)
                       + "\n\nStart a new one with action 'start'.",
                       games, note, dirty=False)
    try:
        pos = int(position)
    except (TypeError, ValueError):
        pos = 0
    if not 1 <= pos <= 9:
        return _finish("A move needs a position from 1 to 9. "
                       "Current board:\n\n" + _render_board(board),
                       games, note, dirty=False)
    if board[pos - 1]:
        return _finish(f"Square {pos} is already taken by "
                       f"{board[pos - 1]} — pick an empty numbered "
                       "square.\n\n" + _render_board(board),
                       games, note, dirty=False)

    board[pos - 1] = "X"
    result = _winner(board)
    if result == "X":
        state["over"] = True
        body = (f"You played square {pos} — and that's a line. "
                "You win! Well played.\n\n" + _render_board(board))
        return _finish(body, games, note, dirty=True)
    if result == "draw":
        state["over"] = True
        body = (f"You played square {pos} — the board is full. "
                "It's a draw.\n\n" + _render_board(board))
        return _finish(body, games, note, dirty=True)

    nova_pos = _nova_move(board, random)
    board[nova_pos] = "O"
    result = _winner(board)
    if result == "O":
        state["over"] = True
        body = (f"You played square {pos}; I played square "
                f"{nova_pos + 1} — and that completes my line. "
                "I win this one.\n\n" + _render_board(board))
    elif result == "draw":
        state["over"] = True
        body = (f"You played square {pos}; I played square "
                f"{nova_pos + 1} — and the board is full. "
                "It's a draw.\n\n" + _render_board(board))
    else:
        body = (f"You played square {pos}; I played square "
                f"{nova_pos + 1}. Your move.\n\n"
                + _render_board(board))
    return _finish(body, games, note, dirty=True)


_NUMBER_PAR = 8


def _pick_secret(rng) -> int:
    """Pick this game's secret number (a seam for tests)."""
    return rng.randint(1, 100)


def _warmth(guess: int, secret: int) -> str:
    """Distance band for a guess: burning <=5, hot <=10, warm <=25,
    else cold."""
    d = abs(guess - secret)
    if d <= 5:
        return "burning"
    if d <= 10:
        return "hot"
    if d <= 25:
        return "warm"
    return "cold"


def _render_number(state) -> str:
    guesses = state["guesses"]
    if not guesses:
        return ("I've thought of a number between 1 and 100. "
                "Take a guess with action 'guess'.")
    secret = state["secret"]
    history = ", ".join(
        f"{g} ({'higher' if secret > g else 'lower'}, "
        f"{_warmth(g, secret)})" for g in guesses)
    return (f"Guesses so far ({len(guesses)}): {history}.\n"
            "My number is still between 1 and 100 — guess again "
            "with action 'guess'.")


def number_guess(action: str = "status", guess: int = 0) -> str:
    """Play the number guessing game against VYUK"""
    action = str(action or "status").strip().lower()
    if action not in ("start", "guess", "status", "quit"):
        return _unknown_action(action, "start, guess, status, quit")
    games, note = _load_games()
    state = games.get("number_guess")

    if action == "start":
        replaced = state is not None and not state.get("over")
        games["number_guess"] = {"secret": _pick_secret(random),
                                 "guesses": [], "over": False}
        body = "New game — "
        if replaced:
            body += "I've scrapped the number I was thinking of. "
        body += _render_number(games["number_guess"])
        return _finish(body, games, note, dirty=True)

    if action == "quit":
        if state is None:
            return _finish("No number-guessing game is in progress.",
                           games, note, dirty=False)
        secret = state.get("secret", "?")
        games.pop("number_guess", None)
        return _finish(f"Game scrapped — my number was {secret}. "
                       "Start a new one any time.", games, note,
                       dirty=True)

    if state is None or not isinstance(state.get("secret"), int) \
            or not isinstance(state.get("guesses"), list):
        return _finish("No number-guessing game is in progress — "
                       "start one with action 'start'.", games, note,
                       dirty=False)

    if action == "status":
        if state.get("over"):
            body = ("That number-guessing game is finished — you "
                    f"found {state['secret']} in "
                    f"{len(state['guesses'])} guesses. Start a new "
                    "game with action 'start'.")
        else:
            body = "Number guessing in progress.\n" \
                + _render_number(state)
        return _finish(body, games, note, dirty=False)

    # action == "guess"
    if state.get("over"):
        return _finish("That game is already finished. Start a new "
                       "one with action 'start'.", games, note,
                       dirty=False)
    try:
        value = int(guess)
    except (TypeError, ValueError):
        value = 0
    if not 1 <= value <= 100:
        return _finish("Give me a whole number between 1 and 100. "
                       "That one doesn't count as a guess.\n"
                       + _render_number(state),
                       games, note, dirty=False)

    secret = state["secret"]
    state["guesses"].append(value)
    attempts = len(state["guesses"])
    if value == secret:
        state["over"] = True
        if attempts <= 6:
            par = (f"Excellent — par is {_NUMBER_PAR} and you beat "
                   "it comfortably.")
        elif attempts <= _NUMBER_PAR:
            par = f"Right on par ({_NUMBER_PAR})."
        else:
            par = (f"Par was {_NUMBER_PAR} — but a win is a win.")
        body = (f"{value} — that's my number! You found it in "
                f"{attempts} guess{'es' if attempts != 1 else ''}. "
                + par)
        return _finish(body, games, note, dirty=True)

    direction = "higher" if secret > value else "lower"
    body = (f"{value} — too {'low' if secret > value else 'high'}: "
            f"my number is {direction}, and you're "
            f"{_warmth(value, secret)}.\n"
            + _render_number(state))
    return _finish(body, games, note, dirty=True)


# ------------------------------------------------------------------
# Minesweeper solver (Phase 9a, plan §5a).
#
# Pure logic over a parsed board — the "decide" half of the
# on-screen game proof. It lives in this module (the parlour
# games' home) deliberately, per the plan's zero-new-files
# verdict: the solver is game logic, and this is where the
# game's logic already lives. That is a named trade-off, not a
# claim that it is the ideal home (plan §8).
#
# Board cells use the plan's §4b enum exactly: "covered",
# "flagged", "revealed 0".."revealed 8", "mine-hit", "unknown".
# Lenient aliases are accepted on input ("blank" for revealed 0,
# a bare digit for "revealed N") because a board may arrive
# from a reader that spells them that way; the solver never
# emits an alias.
#
# THE SAFETY RULE, in one line: only a move proven safe with
# probability 1.0 is ever returned. ``minesweeper_safe_move``
# returns None — never a guess — when no such move exists, and
# the chain halts and asks the user instead. A session that
# ends that way is a correct halt, not a failure.
# ------------------------------------------------------------------

#: Frontier-enumeration bound (plan §5a): a connected frontier
#: bigger than this is not enumerated — the solver returns None
#: for that component rather than burn the decide budget.
_MINESWEEPER_FRONTIER_LIMIT = 20
#: Decide-step budget in ms (plan §4e). Enumeration checks the
#: deadline as it goes; on expiry it returns whatever safe move
#: was already proven from a completed component, else None.
_MINESWEEPER_DECIDE_TIMEOUT_MS = 100


def _minesweeper_number(cell) -> int | None:
    """Revealed number of a cell (0-8), or None when the cell
    is not a revealed number cell."""
    if not isinstance(cell, str):
        return None
    cell = cell.strip().lower()
    if cell == "blank":
        return 0
    if cell.startswith("revealed "):
        rest = cell[len("revealed "):].strip()
        if rest.isdigit() and 0 <= int(rest) <= 8:
            return int(rest)
        return None
    if cell.isdigit() and 0 <= int(cell) <= 8:
        return int(cell)
    return None


def _minesweeper_shape(board):
    """(rows, cols) for a rectangular board, or None when the
    board is not a non-empty rectangle of strings."""
    if not isinstance(board, (list, tuple)) or not board:
        return None
    rows = len(board)
    cols = None
    for line in board:
        if not isinstance(line, (list, tuple)) or not line:
            return None
        if cols is None:
            cols = len(line)
        elif len(line) != cols:
            return None
        for cell in line:
            if not isinstance(cell, str):
                return None
    return rows, cols


def _minesweeper_neighbours(board, row: int, col: int):
    """In-bounds 8-neighbourhood of (row, col), row-major."""
    rows, cols = len(board), len(board[0])
    out = []
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if dr == 0 and dc == 0:
                continue
            r, c = row + dr, col + dc
            if 0 <= r < rows and 0 <= c < cols:
                out.append((r, c))
    return out


def _minesweeper_basic_moves(board):
    """(safe_reveals, certain_mines) from the two basic rules,
    each a sorted list of (row, col):

    - a revealed number whose flagged neighbours equal the
      number: every other covered neighbour is safe;
    - a number whose covered + flagged neighbours equal the
      number: every remaining covered neighbour is a mine.
    """
    reveals: set[tuple[int, int]] = set()
    mines: set[tuple[int, int]] = set()
    rows, cols = len(board), len(board[0])
    for row in range(rows):
        for col in range(cols):
            number = _minesweeper_number(board[row][col])
            if number is None:
                continue
            neighbours = _minesweeper_neighbours(board, row, col)
            flagged = [cell for cell in neighbours
                       if board[cell[0]][cell[1]] == "flagged"]
            covered = [cell for cell in neighbours
                       if board[cell[0]][cell[1]] == "covered"]
            if not covered:
                continue
            if len(flagged) == number:
                reveals.update(covered)
            elif len(flagged) + len(covered) == number:
                mines.update(covered)
    return sorted(reveals), sorted(mines)


def _minesweeper_components(constraints):
    """Split frontier constraints into independent components
    (two frontier cells are linked when they share a
    constraint). Returns a list of (cells, constraints) with
    cells and constraints in deterministic order."""
    parent: dict = {}

    def find(cell):
        while parent[cell] != cell:
            parent[cell] = parent[parent[cell]]
            cell = parent[cell]
        return cell

    for cells, _needed in constraints:
        for cell in cells:
            parent.setdefault(cell, cell)
        first = sorted(cells)[0]
        for cell in sorted(cells)[1:]:
            ra, rb = find(first), find(cell)
            if ra != rb:
                parent[rb] = ra
    groups: dict = {}
    for cells, needed in constraints:
        root = find(sorted(cells)[0])
        group = groups.setdefault(root, ([], []))
        group[0].extend(cell for cell in cells
                        if cell not in group[0])
        group[1].append((cells, needed))
    out = []
    for cells, group_constraints in groups.values():
        out.append((sorted(set(cells)),
                    sorted(group_constraints,
                           key=lambda item: sorted(item[0]))))
    return sorted(out, key=lambda item: item[0])


def _minesweeper_enumerate(cells, constraints, deadline):
    """(safe, mines, placements) over one frontier component:
    cells safe in EVERY consistent mine placement, cells that
    are mines in EVERY consistent placement, and how many
    consistent placements exist. Backtracking with constraint
    pruning. Returns (None, None, None) when the deadline
    trips mid-enumeration (the component's verdict is then
    unproven — never a partial claim). Zero placements means
    the constraints contradict each other: the board was
    misread, and no move from this component can be trusted."""
    index = {cell: i for i, cell in enumerate(cells)}
    cons = []
    for members, needed in constraints:
        cons.append(([index[cell] for cell in members], needed))
    assignment = [False] * len(cells)
    ever_mine = [False] * len(cells)
    ever_safe = [False] * len(cells)
    placements = [0]

    def consistent_upto(assigned_count):
        for members, needed in cons:
            placed = sum(1 for i in members
                         if i < assigned_count and assignment[i])
            open_cells = sum(1 for i in members
                             if i >= assigned_count)
            if placed > needed or placed + open_cells < needed:
                return False
        return True

    def walk(pos):
        # The deadline is checked on EVERY call: a small
        # component finishes in a handful of calls, so a
        # check every N calls would never notice an expired
        # budget on exactly the boards that enumerate fast.
        if time.monotonic() >= deadline:
            return False
        if pos == len(cells):
            placements[0] += 1
            for i, is_mine in enumerate(assignment):
                if is_mine:
                    ever_mine[i] = True
                else:
                    ever_safe[i] = True
            return True
        for is_mine in (False, True):
            assignment[pos] = is_mine
            if consistent_upto(pos + 1):
                if not walk(pos + 1):
                    return False
        assignment[pos] = False
        return True

    if not walk(0):
        return None, None, None
    if placements[0] == 0:
        # No consistent placement: the board contradicts
        # itself (a misread). Nothing is proven safe.
        return set(), set(), 0
    safe = {cells[i] for i in range(len(cells))
            if ever_safe[i] and not ever_mine[i]}
    mines = {cells[i] for i in range(len(cells))
             if ever_mine[i] and not ever_safe[i]}
    return safe, mines, placements[0]


def _minesweeper_constraints(board):
    """[(frozenset(covered neighbours), mines still needed)]
    from every revealed number with mines unaccounted for.
    The solver's single source of constraint truth: the basic
    rules, the components, and the consistency check all read
    these, never a second copy."""
    rows, cols = len(board), len(board[0])
    constraints = []
    for row in range(rows):
        for col in range(cols):
            number = _minesweeper_number(board[row][col])
            if number is None:
                continue
            neighbours = _minesweeper_neighbours(board, row, col)
            flagged = sum(1 for r, c in neighbours
                          if board[r][c] == "flagged")
            covered = [(r, c) for r, c in neighbours
                       if board[r][c] == "covered"]
            remaining = number - flagged
            if covered and remaining > 0:
                constraints.append((frozenset(covered), remaining))
    return constraints


def minesweeper_safe_move(board, *, mine_count=None,
                          frontier_limit: int = _MINESWEEPER_FRONTIER_LIMIT,
                          timeout_ms: int = _MINESWEEPER_DECIDE_TIMEOUT_MS):
    """One provably-safe move, or None.

    Returns ``{"action": "reveal"|"flag", "row": r, "col": c,
    "reason": str}`` — or None when no move can be proven
    safe: the normal 50/50 case, a contradictory board, an
    unread ("unknown") cell, or a frontier too big / slow to
    enumerate inside the budget. None is never a guess: the
    caller halts and asks the user instead.

    Order: first move (centre of an untouched board), basic
    rules, then frontier-constraint enumeration over the
    remaining ambiguous frontier. Deterministic: the first
    safe move in row-major order wins. ``mine_count`` is only
    used by the status helper, not by the move choice.

    Consistency gate: before ANY move is returned, every
    enumerable frontier component is checked for at least one
    consistent mine placement. A board whose constraints
    contradict each other was misread (a correctly-read board
    always admits its true mine placement), and a move argued
    from one number on such a board is not proven safe — a
    wrong flag lands exactly as predicted, so the chain's
    verify step cannot catch it. The solver returns None and
    the chain re-observes instead. Components too big to
    enumerate inside the bound, and a tripped deadline, leave
    the check inconclusive for that component only — they do
    not veto a locally-proven basic move.
    """
    shape = _minesweeper_shape(board)
    if shape is None:
        return None
    rows, cols = shape
    flat = [cell for line in board for cell in line]
    if any(cell == "unknown" for cell in flat):
        return None  # cannot prove safety on a half-read board
    if all(cell == "covered" for cell in flat):
        return {"action": "reveal", "row": rows // 2,
                "col": cols // 2,
                "reason": "first move — the centre cell of an "
                          "untouched board"}
    deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
    reveals, mines = _minesweeper_basic_moves(board)
    constraints = _minesweeper_constraints(board)
    enum_safe: set = set()
    enum_mines: set = set()
    if constraints:
        for cells, group_constraints in _minesweeper_components(
                constraints):
            if len(cells) > frontier_limit:
                continue  # too big to enumerate inside the budget
            safe, certain, placements = _minesweeper_enumerate(
                cells, group_constraints, deadline)
            if safe is None:
                # Deadline tripped mid-component: the verdict is
                # unproven, and no later component can be
                # checked either. A move proven by an EARLIER
                # component would already have been recorded
                # below; nothing more can be claimed this turn.
                break
            if placements == 0:
                # Contradictory board: a misread, not a move.
                return None
            if not enum_safe and safe:
                enum_safe = set(safe)
            if not enum_mines and certain:
                enum_mines = set(certain)
    if reveals:
        row, col = reveals[0]
        return {"action": "reveal", "row": row, "col": col,
                "reason": "a revealed neighbour's flagged mines "
                          "already account for its number, so this "
                          "cell cannot be a mine"}
    if mines:
        row, col = mines[0]
        return {"action": "flag", "row": row, "col": col,
                "reason": "a revealed neighbour's covered cells "
                          "are all mines — flagging this one"}
    if enum_safe:
        row, col = sorted(enum_safe)[0]
        return {"action": "reveal", "row": row, "col": col,
                "reason": "safe in every consistent mine "
                          "placement of its frontier"}
    if enum_mines:
        row, col = sorted(enum_mines)[0]
        return {"action": "flag", "row": row, "col": col,
                "reason": "a mine in every consistent mine "
                          "placement of its frontier"}
    return None


def minesweeper_board_status(board, *, mine_count=None) -> str:
    """'won' | 'lost' | 'playing' | 'unknown'.

    Win is counted from parsed state (all non-mine cells
    revealed) and needs ``mine_count``; without it a finished
    board reads as 'playing' rather than a guessed win. Any
    'unknown' cell makes the status 'unknown' — a board with
    unread cells cannot be judged. 'lost' is a revealed mine.
    """
    shape = _minesweeper_shape(board)
    if shape is None:
        return "unknown"
    rows, cols = shape
    flat = [cell for line in board for cell in line]
    if any(cell == "mine-hit" for cell in flat):
        return "lost"
    if any(cell == "unknown" for cell in flat):
        return "unknown"
    if mine_count is not None:
        try:
            mines = int(mine_count)
        except (TypeError, ValueError):
            return "unknown"
        revealed = sum(1 for cell in flat
                       if _minesweeper_number(cell) is not None)
        if revealed == rows * cols - mines:
            return "won"
    return "playing"


def minesweeper_ambiguous_cells(board):
    """Sorted [(row, col)] of the covered frontier cells the
    solver is choosing between — the cells the halt-and-ask
    message names ("row 4, column 5 or row 4, column 6").
    Empty when there is no frontier (an untouched board, or a
    finished one)."""
    shape = _minesweeper_shape(board)
    if shape is None:
        return []
    rows, cols = shape
    frontier: set[tuple[int, int]] = set()
    for row in range(rows):
        for col in range(cols):
            if _minesweeper_number(board[row][col]) is None:
                continue
            for r, c in _minesweeper_neighbours(board, row, col):
                if board[r][c] == "covered":
                    frontier.add((r, c))
    return sorted(frontier)


def minesweeper_describe_board(board, *, mine_count=None) -> str:
    """The board in words, for status lines and the halt
    message — counts only, never a claim about mines the
    solver has not proven."""
    shape = _minesweeper_shape(board)
    if shape is None:
        return "the board could not be read."
    rows, cols = shape
    flat = [cell for line in board for cell in line]
    revealed = sum(1 for cell in flat
                   if _minesweeper_number(cell) is not None)
    flagged = sum(1 for cell in flat if cell == "flagged")
    covered = sum(1 for cell in flat if cell == "covered")
    status = minesweeper_board_status(board, mine_count=mine_count)
    words = (f"{rows}x{cols} board: {revealed} cell(s) revealed, "
             f"{flagged} flag(s) placed, {covered} still covered")
    if mine_count is not None:
        words += f", {mine_count} mine(s) in total"
    words += f" — {status}."
    return words


# ------------------------------------------------------------------
# 2048 (Proof 4, plan §5b) — pure logic for the browser profile.
#
# The same home as the Minesweeper solver (§11: the solver lives
# in the chat-games module by the zero-new-files trade-off, not
# because it is the ideal home). Everything here is pure: a 4x4
# grid of ints (0 = empty), no capture, no input, no network.
# The driver in core/skills_games.py owns the DOM read, the
# browser_press act, and the verify; this module only knows the
# game's rules and the greedy strategy, stated in full below.
# ------------------------------------------------------------------

#: Arrow-key directions in tie-break order. The solver tries
#: them in this order and keeps the FIRST best score, so a tie
#: is decided by this order, deterministically — "up" first
#: because the corner strategy herds tiles toward the top-left.
_TWO048_DIRECTIONS = ("up", "left", "down", "right")

#: The key browser_press sends for each direction (the page
#: listens for keydown; CDP/extension dispatch produces exactly
#: those — plan §4h). Never a VK/UIA/pywinauto path for a move.
_TWO048_KEYS = {
    "up": "ArrowUp",
    "left": "ArrowLeft",
    "down": "ArrowDown",
    "right": "ArrowRight",
}

#: Snake gradient from the top-left corner: the classic 2048
#: corner strategy herds the largest tiles toward one corner
#: and keeps values decreasing along the snake away from it.
#: The strategy scores a resulting board by this gradient (in
#: log2, so a 1024 does not outweigh sixteen 2s by itself).
_TWO048_SNAKE = (
    (15, 14, 13, 12),
    (8, 9, 10, 11),
    (7, 6, 5, 4),
    (0, 1, 2, 3),
)


def _two048_shape(grid):
    """(4, 4) for a well-formed 2048 grid, else None."""
    if not isinstance(grid, (list, tuple)) or len(grid) != 4:
        return None
    for line in grid:
        if not isinstance(line, (list, tuple)) or len(line) != 4:
            return None
        for value in line:
            if (not isinstance(value, int) or isinstance(value, bool)
                    or value < 0):
                return None
    return (4, 4)


def two048_apply_move(grid, direction):
    """(new_grid, merged, changed): the real 2048 merge rules
    for one arrow key — slide every row/column toward the
    direction, merging each pair of equal neighbours ONCE per
    move, in slide order. ``merged`` is the value the move
    merges (the score the real game adds); ``changed`` is
    False exactly when the arrow key moves nothing — a
    no-change move the chain must never send. Pure logic.
    Raises ValueError on an unknown direction (a programmer
    error: the solver only ever feeds the four known ones)."""
    if direction not in _TWO048_DIRECTIONS:
        raise ValueError(f"unknown 2048 direction {direction!r}")

    def slide_merge(line):
        values = [value for value in line if value]
        out, merged = [], 0
        index = 0
        while index < len(values):
            if (index + 1 < len(values)
                    and values[index] == values[index + 1]):
                out.append(values[index] * 2)
                merged += values[index] * 2
                index += 2
            else:
                out.append(values[index])
                index += 1
        out += [0] * (4 - len(out))
        return out, merged

    new = [[0] * 4 for _ in range(4)]
    merged_total = 0
    if direction == "left":
        for row in range(4):
            new[row], merged = slide_merge(grid[row])
            merged_total += merged
    elif direction == "right":
        for row in range(4):
            reversed_row, merged = slide_merge(grid[row][::-1])
            new[row] = reversed_row[::-1]
            merged_total += merged
    elif direction == "up":
        for col in range(4):
            column, merged = slide_merge(
                [grid[row][col] for row in range(4)])
            for row in range(4):
                new[row][col] = column[row]
            merged_total += merged
    else:  # down
        for col in range(4):
            column, merged = slide_merge(
                [grid[row][col] for row in range(4)][::-1])
            column = column[::-1]
            for row in range(4):
                new[row][col] = column[row]
            merged_total += merged
    return new, merged_total, new != [list(line) for line in grid]


def _two048_snake_value(grid) -> int:
    """The snake-gradient value of a board (log2 weights):
    large tiles near the top-left corner score high, large
    tiles stranded far from the corner score low."""
    total = 0
    for row in range(4):
        for col in range(4):
            value = grid[row][col]
            if value:
                total += (_TWO048_SNAKE[row][col]
                          * (int(value).bit_length() - 1))
    return total


def two048_best_move(grid):
    """The decide step, as pure logic: one greedy move, or
    None when no arrow key changes the board (game over).

    The strategy, in order — no engine, no lookahead search,
    nothing beyond this one-step evaluation (plan §5b):
    (1) maximise the value the move merges — merging is the
    only progress a move makes; (2) keep the largest tile in
    a corner — the corner strategy, which is what stops the
    board fragmenting into unmergeable pairs; (3) maximise
    the snake-gradient value of the resulting board (large
    tiles herded toward the top-left); (4) maximise empty
    cells — room to keep playing. Ties break by direction
    order (up, left, down, right), deterministically, so the
    same board always yields the same move. A move that
    changes nothing is never returned: the caller treats None
    as the game being over, and reports it honestly.
    """
    if _two048_shape(grid) is None:
        return None
    best = None
    for direction in _TWO048_DIRECTIONS:
        new, merged, changed = two048_apply_move(grid, direction)
        if not changed:
            continue
        largest = max(max(line) for line in new)
        corner = 1 if (new[0][0] == largest or new[0][3] == largest
                       or new[3][0] == largest
                       or new[3][3] == largest) else 0
        empties = sum(1 for line in new for value in line
                      if value == 0)
        score = (merged, corner, _two048_snake_value(new), empties)
        if best is None or score > best[0]:
            best = (score, direction, merged)
    if best is None:
        return None
    return {"direction": best[1], "key": _TWO048_KEYS[best[1]],
            "merged": best[2],
            "reason": (f"press {best[1]} — merges {best[2]}, keeps "
                       "the largest tile in a corner")}


def two048_board_status(grid, *, win_tile=2048) -> str:
    """'won' when a tile reaches ``win_tile``, 'lost' when no
    arrow key changes the board, else 'playing'. A malformed
    grid is 'playing' — the parse step is what refuses a bad
    read, never this status."""
    if _two048_shape(grid) is None:
        return "playing"
    if any(value >= win_tile for line in grid for value in line):
        return "won"
    for direction in _TWO048_DIRECTIONS:
        _, _, changed = two048_apply_move(grid, direction)
        if changed:
            return "playing"
    return "lost"


def two048_describe_board(grid) -> str:
    """The board in words, for status lines and the halt
    message — largest tile, tiles on the board, empty cells,
    and the status. Never a claim the parse did not prove."""
    if _two048_shape(grid) is None:
        return "the board could not be read."
    flat = [value for line in grid for value in line]
    tiles = sum(1 for value in flat if value)
    largest = max(flat) if flat else 0
    return (f"4x4 board: {tiles} tile(s), largest {largest}, "
            f"{16 - tiles} empty cell(s) — "
            f"{two048_board_status(grid)}.")


def two048_parse_tiles(tiles):
    """{"ok", "board", "reason"}: a DOM tile list into the 4x4
    grid — the parse half of the DOM read. ``tiles`` is the
    list the browser route returns: one {"value", "row",
    "col"} per tile (row/col 1-based, from the tile-position
    class). A tile set is refused whole, never half-read:
    a non-power-of-two value, a position outside 1..4, two
    tiles in one cell, more than 16 tiles, or no tiles at all
    all fail with the reason named — any of those means the
    page is not the 2048 game, or the DOM read misread it,
    and the chain halts instead of playing on a guessed
    board."""
    if not isinstance(tiles, list) or not tiles:
        return {"ok": False, "board": None,
                "reason": ("the page shows no 2048 tiles — the game "
                           "may not have loaded, or this is not the "
                           "2048 page.")}
    if len(tiles) > 16:
        return {"ok": False, "board": None,
                "reason": (f"the page shows {len(tiles)} tiles for a "
                           "4x4 board — the DOM read misread the "
                           "page, so I stopped rather than play on "
                           "a guessed board.")}
    grid = [[0] * 4 for _ in range(4)]
    for tile in tiles:
        if not isinstance(tile, dict):
            return {"ok": False, "board": None,
                    "reason": "a 2048 tile came back unreadable."}
        value, row, col = (tile.get("value"), tile.get("row"),
                           tile.get("col"))
        if (not isinstance(value, int) or isinstance(value, bool)
                or value < 2 or value & (value - 1)):
            return {"ok": False, "board": None,
                    "reason": (f"a tile has value {value!r}, which "
                               "is not a 2048 tile value — the DOM "
                               "read misread the page.")}
        if (not isinstance(row, int) or isinstance(row, bool)
                or not isinstance(col, int) or isinstance(col, bool)
                or not 1 <= row <= 4 or not 1 <= col <= 4):
            return {"ok": False, "board": None,
                    "reason": (f"a tile sits at row {row!r}, column "
                               f"{col!r}, outside the 4x4 board — "
                               "the DOM read misread the page.")}
        if grid[row - 1][col - 1]:
            return {"ok": False, "board": None,
                    "reason": (f"two tiles sit in row {row}, column "
                               f"{col} — the DOM read misread the "
                               "page, so I stopped rather than play "
                               "on a guessed board.")}
        grid[row - 1][col - 1] = value
    return {"ok": True, "board": grid, "reason": ""}


# ---------------------------------------------------------------------------
# Proof 5 — Solitaire (Classic Klondike), pure logic (plan §5b).
#
# The drag proof: a drag is the weakest hand in the audit (§2d) —
# both drag tools are L1-unverifiable and no drag has ever been
# proven against a real target. The logic below is the ONE
# definition of Klondike the simulated game enacts and the
# driver's verify predicts with (the 2048 precedent): the headless
# proof plays against a SIMULATED board, and the rules are pinned
# independently by hand-computed unit tests — if the definition
# were wrong, those tests fail, and the real game is the arbiter
# at the field check.
#
# A board is a plain dict (JSON-able, ledger-safe):
#   {"tableau": [[card, ...] x 7],      # bottom first, top last
#    "foundations": {"H": [...], "D": [...], "C": [...], "S": [...]},
#    "stock": <int>,                    # face-down cards left
#    "waste": [card, ...]}              # top last
# A card is {"rank": 1..13, "suit": "H"/"D"/"C"/"S",
# "face_up": bool}. A face-DOWN card carries NO rank and NO suit
# (both None): it is hidden state, and the chain must never claim
# to know one — the parse step refuses a face-down card that
# carries an identity, and the decide step only ever reads
# face-up cards. The simulated game keeps its own true deck and
# masks face-down cards to None before the chain ever sees them;
# when a move uncovers one, its identity comes from the next
# OBSERVE, never from a prediction (the verify step matches the
# flipped slot as a wildcard).
# ---------------------------------------------------------------------------

_SOLITAIRE_SUITS = ("H", "D", "C", "S")
_SOLITAIRE_RED = frozenset({"H", "D"})
_SOLITAIRE_RANK_NAMES = {
    1: "A", 11: "J", 12: "Q", 13: "K",
}


def solitaire_card_label(card) -> str:
    """"AH", "10C", "QS" — or "??" for a face-down (hidden) card.
    A hidden card is never named by rank or suit."""
    if not isinstance(card, dict) or not card.get("face_up"):
        return "??"
    rank = card.get("rank")
    name = _SOLITAIRE_RANK_NAMES.get(rank, str(rank))
    return f"{name}{card.get('suit') or '?'}"


def _solitaire_known_cards(board):
    """The face-up cards on the board (tableau, foundations,
    waste), as (rank, suit) pairs — the set the parse step
    checks for duplicates. Face-down cards are not in it:
    their identity is unknown, so they cannot be deduped."""
    known = []
    for pile in (board or {}).get("tableau") or []:
        for card in pile or []:
            if isinstance(card, dict) and card.get("face_up"):
                known.append((card.get("rank"), card.get("suit")))
    for pile in ((board or {}).get("foundations") or {}).values():
        for card in pile or []:
            if isinstance(card, dict) and card.get("face_up"):
                known.append((card.get("rank"), card.get("suit")))
    for card in (board or {}).get("waste") or []:
        if isinstance(card, dict) and card.get("face_up"):
            known.append((card.get("rank"), card.get("suit")))
    return known


def solitaire_parse_board(board):
    """{"ok", "board", "reason"}: a structured Solitaire read
    into a validated board — the parse half of the Solitaire
    read, the same shape as ``two048_parse_tiles``. A board is
    refused whole, never half-read: the tableau must be exactly
    7 piles, the foundations exactly the 4 suits, the stock a
    count, every card well-formed, every face-down card
    identity-free (rank AND suit None — a face-down card that
    claims an identity is a reader claiming to know hidden
    state), every face-up card a real rank/suit, no known card
    twice, at most 52 cards in all, face-down cards only at the
    bottom of a pile, each face-up run descending and
    alternating in colour, each foundation ascending in one
    suit from the Ace. Any of those means the read misread the
    board, and the chain halts instead of playing on a guessed
    board. A partial board (fewer than 52 cards) parses: the
    headless proof plays crafted short boards, and the real
    game always deals 52."""
    if not isinstance(board, dict):
        return {"ok": False, "board": None,
                "reason": "the Solitaire board came back unreadable."}
    tableau = board.get("tableau")
    foundations = board.get("foundations")
    stock = board.get("stock")
    waste = board.get("waste")
    if (not isinstance(tableau, list) or len(tableau) != 7
            or not all(isinstance(pile, list) for pile in tableau)):
        return {"ok": False, "board": None,
                "reason": ("the Solitaire board does not have 7 "
                           "tableau piles — the read misread the "
                           "board, so I stopped rather than play on "
                           "a guessed board.")}
    if (not isinstance(foundations, dict)
            or set(foundations) != set(_SOLITAIRE_SUITS)
            or not all(isinstance(pile, list)
                       for pile in foundations.values())):
        return {"ok": False, "board": None,
                "reason": ("the Solitaire board does not have 4 "
                           "foundation piles — the read misread the "
                           "board.")}
    if (not isinstance(stock, int) or isinstance(stock, bool)
            or stock < 0):
        return {"ok": False, "board": None,
                "reason": ("the Solitaire stock count came back "
                           f"{stock!r} — the read misread the board.")}
    if not isinstance(waste, list):
        return {"ok": False, "board": None,
                "reason": "the Solitaire waste pile came back unreadable."}

    def _check_card(card, where):
        if not isinstance(card, dict):
            return (f"a card {where} came back unreadable — the "
                    "read misread the board.")
        face_up = card.get("face_up")
        if not isinstance(face_up, bool):
            return (f"a card {where} has no face-up state — the "
                    "read misread the board.")
        if not face_up:
            if card.get("rank") is not None or card.get("suit") \
                    is not None:
                return (f"a face-down card {where} carries a rank "
                        "or suit — the read claims to know a hidden "
                        "card, so I stopped rather than play on a "
                        "guessed board.")
            return ""
        rank, suit = card.get("rank"), card.get("suit")
        if (not isinstance(rank, int) or isinstance(rank, bool)
                or not 1 <= rank <= 13 or suit not in _SOLITAIRE_SUITS):
            return (f"a card {where} has rank {rank!r} and suit "
                    f"{suit!r}, which is not a card — the read "
                    "misread the board.")
        return ""

    total = stock
    for index, pile in enumerate(tableau):
        seen_face_up = False
        for position, card in enumerate(pile):
            total += 1
            error = _check_card(
                card, f"in tableau pile {index + 1}, position "
                      f"{position + 1}")
            if error:
                return {"ok": False, "board": None, "reason": error}
            if card.get("face_up"):
                seen_face_up = True
            elif seen_face_up:
                return {"ok": False, "board": None,
                        "reason": (
                            f"tableau pile {index + 1} has a "
                            "face-down card above a face-up card — "
                            "the read misread the board.")}
        for first, second in zip(pile, pile[1:]):
            if first.get("face_up") and second.get("face_up"):
                if (first["rank"] != second["rank"] + 1
                        or (first["suit"] in _SOLITAIRE_RED)
                        == (second["suit"] in _SOLITAIRE_RED)):
                    return {"ok": False, "board": None,
                            "reason": (
                                f"tableau pile {index + 1} is not a "
                                "descending alternating-colour run "
                                f"({solitaire_card_label(first)} over "
                                f"{solitaire_card_label(second)}) — "
                                "the read misread the board.")}
    for suit, pile in foundations.items():
        for position, card in enumerate(pile):
            total += 1
            error = _check_card(
                card, f"in the {suit} foundation, position "
                      f"{position + 1}")
            if error:
                return {"ok": False, "board": None, "reason": error}
            if not card.get("face_up"):
                return {"ok": False, "board": None,
                        "reason": (f"the {suit} foundation holds a "
                                   "face-down card — the read misread "
                                   "the board.")}
            if card.get("suit") != suit or card.get("rank") != position + 1:
                return {"ok": False, "board": None,
                        "reason": (
                            f"the {suit} foundation is not ascending "
                            "from the Ace — the read misread the "
                            "board.")}
    for position, card in enumerate(waste):
        total += 1
        error = _check_card(card, f"in the waste, position "
                                  f"{position + 1}")
        if error:
            return {"ok": False, "board": None, "reason": error}
        if not card.get("face_up"):
            return {"ok": False, "board": None,
                    "reason": ("the waste holds a face-down card — "
                               "the read misread the board.")}
    if total > 52:
        return {"ok": False, "board": None,
                "reason": (f"the board shows {total} cards for a "
                           "52-card deck — the read misread the "
                           "board.")}
    known = _solitaire_known_cards(board)
    if len(known) != len(set(known)):
        return {"ok": False, "board": None,
                "reason": ("the same card appears twice on the board "
                           "— the read misread the board.")}
    return {"ok": True, "board": board, "reason": ""}


def solitaire_can_place_on_tableau(card, target_top):
    """True when face-up ``card`` may be dropped on tableau pile
    ``target_top`` (None = the pile is empty): descending by one,
    alternating colour — or any King onto an empty pile. A
    face-down card is never placeable: the chain does not move
    what it cannot read."""
    if not isinstance(card, dict) or not card.get("face_up"):
        return False
    if target_top is None:
        return card.get("rank") == 13
    if not isinstance(target_top, dict) or not target_top.get("face_up"):
        return False
    return (card.get("rank") == target_top.get("rank") - 1
            and (card.get("suit") in _SOLITAIRE_RED)
            != (target_top.get("suit") in _SOLITAIRE_RED))


def solitaire_can_place_on_foundation(card, foundation_top):
    """True when face-up ``card`` may be dropped on its
    foundation (``foundation_top`` None = the foundation is
    empty): same suit, ascending by one — an Ace onto an empty
    foundation."""
    if not isinstance(card, dict) or not card.get("face_up"):
        return False
    if foundation_top is None:
        return card.get("rank") == 1
    if not isinstance(foundation_top, dict):
        return False
    return (card.get("suit") == foundation_top.get("suit")
            and card.get("rank") == foundation_top.get("rank") + 1)


def _solitaire_stack_is_run(pile, index):
    """True when the cards from ``index`` to the top of ``pile``
    form one draggable stack: all face-up, descending,
    alternating in colour."""
    run = pile[index:]
    if not run or not all(card.get("face_up") for card in run):
        return False
    for first, second in zip(run, run[1:]):
        if (first["rank"] != second["rank"] + 1
                or (first["suit"] in _SOLITAIRE_RED)
                == (second["suit"] in _SOLITAIRE_RED)):
            return False
    return True


def _solitaire_rank_value(label) -> int:
    """1..13 for a card label ("AH" -> 1, "10C" -> 10, "QS" -> 12)."""
    rank = (label or "")[:-1]
    return {"A": 1, "J": 11, "Q": 12, "K": 13}.get(rank) \
        or int(rank)


def solitaire_legal_moves(board):
    """Every legal move, in decide priority order (plan §5b
    Proof 5 — a simple honest strategy, no engine):

    1. foundation drags, lowest rank first — a card that can
       go home always goes home before anything else, and
       playing the 10 before the Jack is what keeps a later
       foundation move legal;
    2. tableau-to-tableau drags that uncover a face-down card;
    3. waste-to-tableau drags;
    4. tableau-to-tableau drags that uncover nothing (never a
       whole pile onto an empty pile — that changes nothing);
    5. draw from the stock (a click, not a drag);
    6. redeal the waste into the stock (a click, not a drag).

    A move is {"kind": "drag", "from": ("tableau", pile, index)
    | ("waste",), "to": ("tableau", pile) | ("foundation", suit),
    "cards": [labels], "uncovers": bool, "reason": str} or
    {"kind": "draw" | "redeal", "reason": str}. "from"/"to" are
    tuples so the driver can map them to screen points and the
    ledger can record them. No move ever depends on a hidden
    card: only face-up cards are read, and a move that would
    need to know one is never built."""
    if solitaire_parse_board(board)["ok"] is False:
        return []
    tableau = board["tableau"]
    foundations = board["foundations"]
    waste = board["waste"]
    foundation_drags = []
    for pile_index, pile in enumerate(tableau):
        if not pile:
            continue
        top = pile[-1]
        if not top.get("face_up"):
            continue
        suit = top.get("suit")
        foundation = foundations[suit]
        if solitaire_can_place_on_foundation(
                top, foundation[-1] if foundation else None):
            foundation_drags.append({
                "kind": "drag",
                "from": ("tableau", pile_index, len(pile) - 1),
                "to": ("foundation", suit),
                "cards": [solitaire_card_label(top)],
                "uncovers": (len(pile) >= 2
                             and not pile[-2].get("face_up")),
                "reason": (f"drag {solitaire_card_label(top)} to "
                           f"the {suit} foundation"),
            })
    if waste:
        top = waste[-1]
        suit = top.get("suit")
        foundation = foundations[suit]
        if solitaire_can_place_on_foundation(
                top, foundation[-1] if foundation else None):
            foundation_drags.append({
                "kind": "drag", "from": ("waste",),
                "to": ("foundation", suit),
                "cards": [solitaire_card_label(top)],
                "uncovers": False,
                "reason": (f"drag {solitaire_card_label(top)} from "
                           f"the waste to the {suit} foundation"),
            })
    foundation_drags.sort(key=lambda move: (
        _solitaire_rank_value(move["cards"][0]),
        0 if move["from"][0] == "tableau" else 1,
        move["from"][1] if move["from"][0] == "tableau" else 7))
    uncovering, waste_to_tableau, plain_tableau = [], [], []
    for pile_index, pile in enumerate(tableau):
        for start in range(len(pile)):
            if not _solitaire_stack_is_run(pile, start):
                continue
            head = pile[start]
            uncovers = (start > 0
                        and not pile[start - 1].get("face_up"))
            for target in range(7):
                if target == pile_index:
                    continue
                target_pile = tableau[target]
                target_top = target_pile[-1] if target_pile else None
                if not solitaire_can_place_on_tableau(head, target_top):
                    continue
                if not target_pile and start == 0:
                    continue  # whole pile onto an empty pile: no-op
                move = {
                    "kind": "drag",
                    "from": ("tableau", pile_index, start),
                    "to": ("tableau", target),
                    "cards": [solitaire_card_label(card)
                              for card in pile[start:]],
                    "uncovers": uncovers,
                    "reason": (
                        f"drag {solitaire_card_label(head)}"
                        f"{' and ' + str(len(pile) - start - 1) + ' card(s)' if len(pile) - start > 1 else ''} "
                        f"onto tableau pile {target + 1}"
                        + (" — it uncovers a face-down card"
                           if uncovers else "")),
                }
                (uncovering if uncovers else plain_tableau).append(move)
    if waste:
        top = waste[-1]
        for target in range(7):
            target_pile = tableau[target]
            target_top = target_pile[-1] if target_pile else None
            if solitaire_can_place_on_tableau(top, target_top):
                waste_to_tableau.append({
                    "kind": "drag", "from": ("waste",),
                    "to": ("tableau", target),
                    "cards": [solitaire_card_label(top)],
                    "uncovers": False,
                    "reason": (f"drag {solitaire_card_label(top)} "
                               f"from the waste onto tableau pile "
                               f"{target + 1}"),
                })
    moves = foundation_drags + uncovering + waste_to_tableau + plain_tableau
    if board.get("stock", 0) > 0:
        moves.append({"kind": "draw",
                      "reason": "no drag is available — draw a card "
                                "from the stock"})
    elif waste:
        moves.append({"kind": "redeal",
                      "reason": ("no drag is available and the stock "
                                 "is empty — turn the waste over into "
                                 "a new stock")})
    return moves


def solitaire_best_move(board, *, played_drags=()):
    """The decide step, as pure logic: the first legal move in
    ``solitaire_legal_moves`` order — or None when no move is
    available. One guard against ping-pong: a non-uncovering
    tableau-to-tableau drag already played this session is
    skipped (foundation drags, uncovering drags, and
    waste moves can never repeat — the card leaves, or a
    face-down card flips — so they are never skipped). None
    means the game is over when the board agrees
    (``solitaire_board_status`` says "lost"); when it does not,
    the only moves left are repeats, and the chain halts and
    asks instead of looping them."""
    played = {(tuple(move[0]), tuple(move[1]))
              for move in (played_drags or [])}
    for move in solitaire_legal_moves(board):
        if move["kind"] != "drag":
            return move
        if (move["from"][0] == "tableau"
                and move["to"][0] == "tableau"
                and not move.get("uncovers")
                and (tuple(move["from"]), tuple(move["to"])) in played):
            continue
        return move
    return None


def solitaire_apply_move(board, move):
    """The new board after a legal DRAG, or None when the drag
    is illegal. Pure logic — the one definition the simulated
    game enacts and the driver's verify predicts with. Moving
    a stack off a pile flips the newly exposed card face-up:
    its identity is whatever the board stored for it — the
    simulated game's true card, or None (a wildcard the verify
    step matches against any face-up card) on the chain's
    masked board, where the identity only arrives with the
    next observe. Draws and redeals are NOT applied here: the
    drawn card's identity is hidden in the stock, so no
    prediction can name it — the verify step checks a draw
    structurally instead (stock - 1, waste + 1, everything
    else identical)."""
    if not isinstance(move, dict) or move.get("kind") != "drag":
        return None
    if solitaire_parse_board(board)["ok"] is False:
        return None
    import copy as _copy

    new = _copy.deepcopy(board)
    source, target = move.get("from"), move.get("to")
    if not isinstance(source, (list, tuple)) \
            or not isinstance(target, (list, tuple)):
        return None
    if source[0] == "tableau":
        pile_index, start = source[1], source[2]
        pile = new["tableau"][pile_index]
        if not _solitaire_stack_is_run(pile, start):
            return None
        cards = pile[start:]
        head = cards[0]
    elif source[0] == "waste":
        if not new["waste"]:
            return None
        cards = [new["waste"][-1]]
        head = cards[0]
    else:
        return None
    if target[0] == "tableau":
        target_pile = new["tableau"][target[1]]
        if not solitaire_can_place_on_tableau(
                head, target_pile[-1] if target_pile else None):
            return None
        if (not target_pile and source[0] == "tableau"
                and len(cards) == len(new["tableau"][source[1]])):
            return None  # whole pile onto an empty pile: no-op
    elif target[0] == "foundation":
        suit = target[1]
        if head.get("suit") != suit or len(cards) != 1:
            return None
        foundation = new["foundations"][suit]
        if not solitaire_can_place_on_foundation(
                head, foundation[-1] if foundation else None):
            return None
    else:
        return None
    flipped_unknown = False
    if source[0] == "tableau":
        del new["tableau"][source[1]][source[2]:]
        left = new["tableau"][source[1]]
        if left and not left[-1].get("face_up"):
            left[-1]["face_up"] = True
            # The flipped card's identity is unknown on a masked
            # board (rank/suit None) — the trailing parse below
            # would refuse a face-up card with no identity, so a
            # flip that produces one skips it: the only new
            # structure the move created is that flip, and it was
            # already legality-checked above.
            flipped_unknown = left[-1].get("rank") is None
    else:
        new["waste"].pop()
    if target[0] == "tableau":
        new["tableau"][target[1]].extend(cards)
    else:
        new["foundations"][target[1]].extend(cards)
    if not flipped_unknown \
            and solitaire_parse_board(new)["ok"] is False:
        return None
    return new


def solitaire_boards_match(predicted, actual) -> bool:
    """True when ``actual`` is exactly ``predicted`` — except
    that a predicted face-up card with no identity (the flipped
    card of ``solitaire_apply_move`` on a masked board) matches
    ANY face-up card in that slot: the flip's identity arrives
    with the next observe, so the verify step predicts "a
    face-up card here", never which one. Every other slot must
    match exactly (rank, suit, face-up state), and the stock
    count must match."""
    if not isinstance(predicted, dict) or not isinstance(actual, dict):
        return False
    if predicted.get("stock") != actual.get("stock"):
        return False

    def _cards_match(expected, seen):
        if not isinstance(expected, dict) or not isinstance(seen, dict):
            return False
        if expected.get("face_up") != seen.get("face_up"):
            return False
        if expected.get("face_up") and expected.get("rank") is None:
            return True  # the flipped-card wildcard
        return (expected.get("rank") == seen.get("rank")
                and expected.get("suit") == seen.get("suit"))

    def _piles_match(expected_piles, seen_piles):
        if len(expected_piles) != len(seen_piles):
            return False
        for expected, seen in zip(expected_piles, seen_piles):
            if len(expected) != len(seen):
                return False
            if not all(_cards_match(e, s)
                       for e, s in zip(expected, seen)):
                return False
        return True

    if not _piles_match(predicted.get("tableau") or [],
                        actual.get("tableau") or []):
        return False
    for suit in _SOLITAIRE_SUITS:
        if not _piles_match(
                [(predicted.get("foundations") or {}).get(suit) or []],
                [(actual.get("foundations") or {}).get(suit) or []]):
            return False
    return _piles_match([predicted.get("waste") or []],
                        [actual.get("waste") or []])


def solitaire_board_status(board) -> str:
    """'won' when every foundation holds all 13 cards, 'lost'
    when no legal move exists at all (no drag, no draw, no
    redeal), else 'playing'. A malformed board is 'playing' —
    the parse step is what refuses a bad read, never this
    status."""
    if not isinstance(board, dict):
        return "playing"
    foundations = board.get("foundations") or {}
    if all(len(pile) == 13 for pile in foundations.values()) \
            and len(foundations) == 4:
        return "won"
    if not solitaire_legal_moves(board):
        return "lost"
    return "playing"


def solitaire_describe_board(board) -> str:
    """The board in words, for status lines and the halt
    message — foundations, face-down cards left, waste top,
    stock count, and the status. Never a claim the parse did
    not prove, and never the identity of a hidden card."""
    if solitaire_parse_board(board)["ok"] is False:
        return "the board could not be read."
    foundations = board["foundations"]
    counts = ", ".join(
        f"{suit} {len(foundations[suit])}/13"
        for suit in _SOLITAIRE_SUITS)
    face_down = sum(
        1 for pile in board["tableau"] for card in pile
        if not card.get("face_up"))
    waste_top = (solitaire_card_label(board["waste"][-1])
                 if board["waste"] else "empty")
    return (f"Klondike: foundations {counts}; {face_down} face-down "
            f"card(s) left in the tableau; waste top {waste_top}; "
            f"stock {board['stock']}. "
            f"{solitaire_board_status(board)}.")
