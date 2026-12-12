"""
Games pack for VYUK (v5.13) — five playable games the user plays
against VYUK by voice or chat: tic-tac-toe, hangman, number guessing,
a trivia quiz, and a Wordle-style word game.

Every tool is a single entry point with an `action` enum
(start / the game's verb / status / quit), because that's how a
conversation flows: the brain calls start once, then move/guess/
answer repeatedly. EVERY result renders the full current game state
as plain text — board, gallows, word figure, question — so the brain
can narrate it back verbatim and the user always knows where the
game stands.

Storage follows the plans/snippets discipline: state lives in
data/games.json via the established config.DATA_DIR seam (resolved
lazily behind _store_path() so tests can point it elsewhere). One
active game per type; starting a new one replaces the old, and the
result says so. Loads are hardened at the boundary — a corrupt file
is disclosed and treated as fresh, invalid per-game entries are
dropped and counted — and saves are atomic (temp file + os.replace).

These tools mutate VYUK's own data file, so they are NOT read-only
(the remember_* precedent) and they are ungated — they're games.

Difficulty honesty: tic-tac-toe VYUK plays a fixed heuristic —
win if possible, block if needed, else centre/corner/random — NOT
full minimax. A game VYUK literally cannot lose is no fun; the tool
description says "plays to win but can be beaten".

Wiring: the parent (core/funnel/tools_registry.py) calls register_all(registry) — this
module never touches the registry singleton itself.
"""

import hashlib
import json
import os
import random
import re
import threading
import time
from pathlib import Path

# INTENTIONAL: the old module's namespace carried its stdlib imports
# (json, os, random, Path) and every private helper/constant, and one
# live importer (core/skills_creative_play.py, function-local
# `from . import skills_games`) reads _HANGMAN_WORDS and _WORDLE_WORDS
# via module attribute — so the facade re-exports ALL of them, and
# the dir() diff vs pre-split is empty in both directions (§2 P2;
# the leaked-import lesson from prior batches). No importer changes.
from .skills_games_helpers import (
    _GAME_KEYS,
    _finish,
    _load_games,
    _save_games,
    _store_path,
    _unknown_action,
)
from .skills_games_classic import (
    _NUMBER_PAR,
    _TTT_LINES,
    _nova_move,
    _pick_secret,
    _render_board,
    _render_number,
    _warmth,
    _winner,
    minesweeper_ambiguous_cells,
    minesweeper_board_status,
    minesweeper_describe_board,
    minesweeper_safe_move,
    number_guess,
    solitaire_apply_move,
    solitaire_best_move,
    solitaire_board_status,
    solitaire_boards_match,
    solitaire_card_label,
    solitaire_describe_board,
    solitaire_parse_board,
    tic_tac_toe,
    two048_apply_move,
    two048_best_move,
    two048_board_status,
    two048_describe_board,
    two048_parse_tiles,
)
from .skills_games_word import (
    _GALLOWS,
    _HANGMAN_WORDS,
    _MAX_WRONG,
    _WORDLE_MAX_GUESSES,
    _WORDLE_WORDS,
    _hangman_wrong,
    _pick_target,
    _pick_word,
    _render_hangman,
    _render_word_game,
    _score,
    hangman,
    word_game,
)
from .skills_games_quiz import (
    _TRIVIA_BANK,
    _TRIVIA_ROUNDS,
    _deal_questions,
    _render_question,
    _trivia_verdict,
    trivia_quiz,
)


def register_all(registry) -> None:
    """Register every Games pack tool on a ToolRegistry-like object."""
    _action = lambda verbs: {  # noqa: E731 — tiny schema helper
        "type": "string", "enum": verbs,
        "description": "What to do: " + ", ".join(verbs)}
    registry.register(
        name="tic_tac_toe",
        description="Play tic-tac-toe against VYUK — the user is X, VYUK is O. One entry point: action 'start' begins a new game (scrapping any unfinished one), 'move' plays a square by position 1–9, 'status' shows the board, 'quit' abandons the game. VYUK plays to win but can be beaten — it takes a win when offered and blocks the user's win, otherwise plays centre/corner at random rather than perfect strategy. Every result shows the full board, with empty squares numbered.",
        parameters={
            "type": "object",
            "properties": {
                "action": _action(["start", "move", "status", "quit"]),
                "position": {"type": "integer",
                             "description": "For action 'move': the square to play, 1–9 as shown on the board"},
            },
            "required": ["action"],
        },
        handler=tic_tac_toe,
    )
    registry.register(
        name="hangman",
        description="Play hangman against VYUK action 'start' begins a game with a word from VYUK's built-in bank of common English words (4–9 letters), 'guess' tries ONE letter, 'status' shows the gallows and word figure, 'quit' abandons the game and reveals the word. Six misses lose the game; repeat guesses are free. Every result shows the full gallows figure, the word as blanks and revealed letters, and the wrong letters so far.",
        parameters={
            "type": "object",
            "properties": {
                "action": _action(["start", "guess", "status", "quit"]),
                "letter": {"type": "string",
                           "description": "For action 'guess': a single letter A–Z"},
            },
            "required": ["action"],
        },
        handler=hangman,
    )
    registry.register(
        name="number_guess",
        description="Play the number-guessing game: VYUK thinks of a number between 1 and 100. action 'start' begins, 'guess' offers a number — VYUK answers higher/lower plus how warm the guess is (burning within 5, hot within 10, warm within 25, otherwise cold) — 'status' lists the guesses so far without revealing the number, 'quit' gives up and reveals it. Guesses outside 1–100 don't count.",
        parameters={
            "type": "object",
            "properties": {
                "action": _action(["start", "guess", "status", "quit"]),
                "guess": {"type": "integer",
                          "description": "For action 'guess': your number, 1–100"},
            },
            "required": ["action"],
        },
        handler=number_guess,
    )
    registry.register(
        name="trivia_quiz",
        description="Play a five-question trivia round from VYUK's built-in bank (48+ timeless general-knowledge questions across science, geography, history, sport, arts and tech — no facts that expire). action 'start' deals 5 fresh questions, 'answer' answers the current one with the letter A–D or the exact answer text and scores it immediately (a wrong answer is shown the right one), 'status' re-shows the current question and score, 'quit' abandons the round.",
        parameters={
            "type": "object",
            "properties": {
                "action": _action(["start", "answer", "status", "quit"]),
                "answer": {"type": "string",
                           "description": "For action 'answer': the letter A–D or the answer text"},
            },
            "required": ["action"],
        },
        handler=trivia_quiz,
    )
    registry.register(
        name="word_game",
        description="Play a Wordle-style word game: VYUK picks a five-letter target word from its built-in list and the user has 6 guesses. action 'start' begins, 'guess' scores any five-letter word (guesses just need five letters — only the target is guaranteed to come from the list), 'status' shows all guesses so far, 'quit' gives up and reveals the word. Feedback is per letter: green = right letter, right place; yellow = in the word, wrong place; dark = not in the word — with duplicate letters scored by the classic two-pass rule, so a letter never earns more marks than it appears in the target.",
        parameters={
            "type": "object",
            "properties": {
                "action": _action(["start", "guess", "status", "quit"]),
                "guess": {"type": "string",
                          "description": "For action 'guess': a five-letter word"},
            },
            "required": ["action"],
        },
        handler=word_game,
    )
    # Phase 9b (plan §4g/§6): ONE thin registry tool for on-screen
    # game sessions. It is THIN on purpose: start confirm-gates
    # and starts the session driver; stop sets the stop flag;
    # status reads the ChainState / ledger and reports. The
    # handler does NO observing, NO deciding, NO clicking, NO
    # verifying — the work is done by the existing tools in
    # sequence through live_chain(), and a handler that did the
    # work itself would be the monolith this plan removed.
    registry.register(
        name="play_game",
        description="Play a game on screen by voice — VYUK plays Microsoft Minesweeper (Classic, Beginner) in its own window, or 2048 in your real browser, one verified move at a time, while you watch. action 'start' begins a session (asks first, every time — Minesweeper: max 100 moves, max 30 minutes; 2048: max 1000 moves, max 60 minutes; one session at a time; the game must already be open — Minesweeper in Classic mode, Beginner difficulty, or 2048 in a browser tab); 'stop' ends the running session at once; 'status' reports the game, moves played, and the board in words from the session record. Only games with an approved profile can be played — asking for any other game is refused by name. VYUK never plays ranked or online modes, never guesses a 50/50 cell, never spends money or chats in a game, and stops the moment you say stop.",
        parameters={
            "type": "object",
            "properties": {
                "action": _action(["start", "stop", "status"]),
                "game": {"type": "string",
                         "description": "For action 'start': the game to play by profile id (default 'minesweeper-classic'; '2048-browser' plays 2048 in your real browser)"},
            },
            "required": ["action"],
        },
        handler=play_game,
    )
    # Phase 12 reflex entry (Wave 3 load-bearing fix-up,
    # 2026-12-05): the fast loop for Dino / the clicker — the
    # rule-set factories and ReflexSession live in
    # core/desktop/reflex_loop.py; this tool is the voice entry
    # that observes the screen, arms the loop and stops it.
    registry.register(
        name="reflex_game",
        description="Play Chrome's Dino game (or the moving-target clicker) with VYUK's real-time reflex loop — the fast loop that reads only what changed on screen many times a second and reacts in milliseconds. action 'start' opens the game if it isn't already on screen (Dino: chrome://dino), finds the game from a slow look at the screen, arms the reflex loop (60 fps; Dino jumps by pressing Space the moment an obstacle enters the trigger strip), and says when it's running; 'stop' halts it within one iteration and reports the run; 'status' reports the live run (iterations, jumps, p50/p95 step time). Say 'play dino' to start Dino, 'stop' to end it. VYUK never plays ranked or online games, and stops the moment you say stop.",
        parameters={
            "type": "object",
            "properties": {
                "action": _action(["start", "stop", "status"]),
                "game": {"type": "string",
                         "description": "For action 'start': which reflex game — 'dino' (Chrome's offline Dino, default) or 'clicker' (the moving-target clicker page, which must already be open)"},
                "max_seconds": {"type": "integer",
                                "description": "For action 'start': longest the loop may run before it stops itself, in seconds (default 300, max 3600)"},
            },
            "required": ["action"],
        },
        handler=reflex_game,
    )

# ---------------------------------------------------------------------------
# Phase 9b — on-screen game sessions (plan §4g/§4i/§5a, Part B).
#
# The composition layer: the AI already has the brain; this is the
# brain thinking THROUGH its tools. A session is a live-built
# chain, not a recorded programme and not a monolithic tool: the
# driver below holds a ChainState dict (plan §4b); for each turn
# it asks a step builder to build the turn's steps from the
# current state; core/brain/teach.py::live_chain executes those
# steps in order through the injected executor (funnel for
# effectful tool calls, direct calls for read-only reads),
# verifying each step's result against its spec BEFORE the next
# step is built or run. A failed step, a builder that cannot
# build a provably-safe next step, or a stop/cap/focus check that
# trips halts the chain immediately with the reason named and the
# per-step evidence attached. No step ever runs on a guess from
# a previous step; no step runs after a failure.
#
# Profiles are DATA (plan §4i), not modules: the chain knows
# nothing about any game except through its GAME_PROFILES entry.
# A game with no approved profile is refused by name (§4j).
# The driver runs the chain on a worker thread, never the GUI
# thread, and never blocks chat. Every provider the driver
# touches (capture, window, cursor, integrity, executor) is
# injectable, so the whole chain is testable headless with fake
# boards — the real Windows seams are the defaults, reached
# through lazy imports so importing this module stays cheap and
# never drags Win32 in on a machine without it.
# ---------------------------------------------------------------------------

#: Starting-hypothesis colour map for the Store Minesweeper
#: board (plan §5a): the classic number colours (1 blue, 2 green,
#: 3 red, 4 dark blue, 5 maroon, 6 cyan, 7 black, 8 grey) plus a
#: separable covered/blank pair. FIELD-CHECK: the 9c field check
#: must confirm or correct these constants in this ONE place
#: against the real Store board — a wrong map fails closed
#: (the reader halts with the unrecognised cells named), it
#: never guesses. The values below are the same separable set
#: the 9a tests prove the reader accepts.
_PROFILE_COLOUR_MAP = {
    "covered": [(120, 150, 190)],
    "flagged": [(255, 0, 0)],
    "revealed 0": [(225, 225, 225)],
    "revealed 1": [(0, 0, 255)],
    "revealed 2": [(0, 128, 0)],
    "revealed 3": [(255, 0, 0)],
    "revealed 4": [(0, 0, 128)],
    "revealed 5": [(128, 0, 0)],
    "revealed 6": [(0, 128, 128)],
    "revealed 7": [(0, 0, 0)],
    "revealed 8": [(128, 128, 128)],
    "mine-hit": [(220, 60, 60)],
}

#: Every game gets a profile as DATA (plan §4i). All fields are
#: mandatory — _validate_profile refuses a profile missing any
#: of them, so a half-written profile can never load and play.
GAME_PROFILES = {
    "minesweeper-classic": {
        "id": "minesweeper-classic",
        "display_name": "Microsoft Minesweeper (Classic)",
        # How the chain finds and confirms the game window. The
        # title is the primary finder; the process names are the
        # fallback for the UIPI pid lookup when the window handle
        # cannot yield one. FIELD-CHECK: confirm the process
        # name(s) against Task Manager on the real PC.
        "process_names": ("Minesweeper.exe",),
        "window_title_match": "Minesweeper",
        # VYUK never downloads or installs a game. Honest
        # prerequisite: the user installs it from the Store
        # first (free, ads remain — VYUK never pays to remove
        # them, and never clicks the remove-ads offer).
        "install_source": (
            "Microsoft Store — search 'Microsoft Minesweeper' "
            "(publisher Microsoft/Xbox); free. Install it first; "
            "VYUK never downloads or installs a game."),
        # Anti-cheat / ToS allowlist (plan §4j), decided at
        # profile time, never guessed at runtime. Classic mode
        # only: Daily Challenge, Adventure mode, and any mode
        # with a leaderboard or another player's score are
        # refused by the mode check at session start (a
        # non-Classic board fails calibration).
        "allowlist": {
            "tos_checked": True,
            "tos_date": "2026-12-04",
            "tos_clause": (
                "Microsoft Casual Games — single-player puzzle; "
                "Classic mode has no ranked play, no anti-cheat, "
                "no other humans, no money."),
            "checker": "Phase 9 plan §5a (profile-time check)",
            "anti_cheat": "none in Classic mode",
            "modes_allowed": ("Classic",),
            "modes_refused": ("Daily Challenge", "Adventure"),
        },
        "window_mode": (
            "windowed — exclusive fullscreen is a refusal, and "
            "the board must be the Beginner 9x9 in Classic mode."),
        "calibration": {
            "anchors": {"covered": (120, 150, 190), "rows": 9,
                        "cols": 9, "tolerance": 20.0,
                        "min_fill": 0.7},
            "confidence_threshold": 0.7,
            "on_failure": (
                "bring the game to the front in Classic mode, "
                "Beginner difficulty, and dismiss the pop-up"),
        },
        "read": {
            "colour_map": _PROFILE_COLOUR_MAP,
            "tolerance": 20.0,
            "sample": (
                "each cell's centre pixel plus a 5x5 lattice vote "
                "(inner 60%), never a single pixel"),
            "states": ("covered", "flagged", "revealed 0-8",
                       "mine-hit", "unknown"),
        },
        "moves": {
            # Reveal is a left click through click_anywhere's
            # raw point rung (confirm-first: the session confirm
            # authorises the re-issue, only inside the board
            # rect). Flag is a RIGHT click — click_anywhere has
            # no right-click action, so the flag step rides the
            # existing mouse_control right_click verb through
            # the same funnel, the same fence, the same session
            # confirm (see §12 of the plan). No chord-click in
            # Phase 9.
            "reveal": {
                "tool": "click_anywhere",
                "input": "mouse left click (by=point, after the user says yes)",
                "target": "cell centre from calibration",
            },
            "flag": {
                "tool": "mouse_control",
                "input": "mouse right click",
                "target": "cell centre from calibration",
            },
        },
        "solver": {
            "rules": ("basic rules, then frontier-constraint "
                      "enumeration",),
            "frontier_limit": 20,
            "timeout_ms": 100,
            "safety": "only a move proven safe with probability 1.0",
        },
        "end_detection": {
            "win": "all 71 non-mine cells revealed (counted from "
                   "parsed state, not from a dialog)",
            "lose": "a mine revealed (mine-hit cell), or the "
                    "game-over dialog's pixel signature",
            "mine_count": 10,
        },
        "ambiguity_conditions": (
            "unknown cell", "no provably-safe move",
            "pop-up/dialog covering the board",
            "board changed unexpectedly between observe and act",
            "game window resized mid-session"),
        "input_channel": (
            "SendInput mouse (absolute move + click) via "
            "click_anywhere point rung (reveal) / mouse_control "
            "right_click (flag)"),
        "probe": (
            "cursor move to a board-corner cell centre + "
            "read-back (no click); the first real move is the "
            "live probe"),
        "caps": {"max_moves": 100, "max_minutes": 30,
                 "max_sessions": 1},
        # Optional, profile-driven wording for the session start
        # line and the typed-hook confirm (Proof 4): the Minesweeper
        # values keep the 9b/9c lines byte-identical.
        "start_extra": " (Classic, Beginner)",
        "session_blurb": (
            "I'll play one verified move at a time and stop the "
            "moment the board leaves me guessing."),
        "confirm_note": (
            "VYUK plays one verified move at a time and never "
            "guesses a 50/50 cell."),
    },
    # Proof 4 (plan §5b) — 2048 in the browser. The SAME live_chain
    # composition as Minesweeper, a different profile: the state
    # source is the DOM (exact tile values, never pixels), the
    # input is scancode-free arrow keys through the existing
    # browser route, and the verify is the merge rule plus one
    # spawn. No chain change, no new tool — the profile is data.
    "2048-browser": {
        "id": "2048-browser",
        "display_name": "2048 (in the browser)",
        # The game lives in a browser tab: the window is the
        # browser's, and its title carries the tab title
        # ("2048 - Google Chrome"). The process names are the
        # fallback for the pid lookup only — the UIPI pre-flight
        # does NOT apply here (see below): browser_press is
        # CDP/extension key dispatch, not SendInput, so Windows
        # integrity levels cannot block it.
        "process_names": ("chrome.exe", "msedge.exe", "firefox.exe"),
        "window_title_match": "2048",
        # VYUK never downloads or installs a game. Honest
        # prerequisite: the user opens the game in their real
        # browser first (free, no account, no install).
        "install_source": (
            "Open https://play2048.co in your real browser (free, "
            "no account). VYUK never downloads or installs a game."),
        # Anti-cheat / ToS allowlist (plan §4j), decided at
        # profile time, never guessed at runtime. A static
        # single-player web puzzle: no account, no ranked play,
        # no anti-cheat, no other humans, no money.
        "allowlist": {
            "tos_checked": True,
            "tos_date": "2026-12-04",
            "tos_clause": (
                "2048 (play2048.co) — single-player web puzzle; "
                "no account, no ranked play, no anti-cheat, no "
                "other humans, no money."),
            "checker": "Phase 9 Proof 4 (profile-time check)",
            "anti_cheat": "none — a static web page",
            "modes_allowed": ("Classic 4x4",),
            "modes_refused": ("any timed / multiplayer variant",),
        },
        "window_mode": (
            "the game open in a tab of your real browser, the "
            "browser window in the foreground, the 2048 tab "
            "active — exclusive fullscreen is a refusal."),
        "calibration": {
            # No pixel calibration: the DOM is the reader, so
            # the anchors are the tile selectors, and the
            # confidence threshold is 1.0 — a tile set that does
            # not parse exactly is refused whole, never guessed.
            "anchors": {
                "tile_selector": ".tile-container .tile",
                "tile_class": ("tile tile-<value> "
                               "tile-position-<col>-<row>"),
                "score_selector": ".score-container",
                "over_selector": ".game-over",
            },
            "confidence_threshold": 1.0,
            "on_failure": (
                "open https://play2048.co in your browser and make "
                "sure the 4x4 grid is showing"),
        },
        "read": {
            "dom": {
                "tile_selector": ".tile-container .tile",
                "position_class": "tile-position-<col>-<row>",
                "score_selector": ".score-container",
                "over_selector": ".game-over",
            },
            "tolerance": 0,
            "sample": (
                "tile values + positions read exactly from the "
                "DOM classes, never sampled from pixels"),
            "states": ("empty", "2", "4", "8", "16", "32", "64",
                       "128", "256", "512", "1024", "2048"),
        },
        "moves": {
            # Arrow keys through the existing browser_press tool
            # (CDP / extension key dispatch — the page listens
            # for keydown, and dispatch produces exactly those).
            # No mouse at all in this profile; no VK/UIA/
            # pywinauto path for a game move, ever (plan §4h).
            # The scancode SendInput fallback is built ONLY if
            # the field check proves the page ignores
            # browser_press — not speculatively.
            "up": {"tool": "browser_press", "input": "arrow key",
                   "key": "ArrowUp"},
            "left": {"tool": "browser_press", "input": "arrow key",
                     "key": "ArrowLeft"},
            "down": {"tool": "browser_press", "input": "arrow key",
                     "key": "ArrowDown"},
            "right": {"tool": "browser_press", "input": "arrow key",
                      "key": "ArrowRight"},
        },
        "solver": {
            "rules": ("greedy, one step, no search: maximise the "
                      "value the move merges, then keep the largest "
                      "tile in a corner, then the snake-gradient "
                      "value of the resulting board, then empty "
                      "cells; ties break up, left, down, right",),
            "frontier_limit": 4,
            "timeout_ms": 100,
            "safety": ("only a move that changes the board — a "
                       "no-change arrow is never sent; no move "
                       "changes the board means the game is over"),
        },
        "end_detection": {
            "win": "a 2048 tile on the board",
            "lose": "no arrow key changes the board",
            "win_tile": 2048,
        },
        "ambiguity_conditions": (
            "DOM tile set unreadable or inconsistent",
            "the page is not the 2048 game",
            "no arrow key changes the board",
            "the browser window lost focus"),
        "input_channel": (
            "browser_press (CDP / extension key dispatch) — "
            "arrow keys as page keydown events"),
        "probe": (
            "DOM tile change — the first real move is the live "
            "probe (no cursor probe: a keyboard game has no "
            "point to aim at)"),
        # A game to 2048 takes hundreds of moves; the caps are
        # sized for that, and the headless proof overrides the
        # win tile down (like 9c overrides the move cap).
        "caps": {"max_moves": 1000, "max_minutes": 60,
                 "max_sessions": 1},
        "start_extra": "",
        "session_blurb": (
            "I'll press one arrow key at a time and verify every "
            "move against the tiles."),
        "confirm_note": (
            "VYUK presses one arrow key at a time and verifies "
            "every move against the tiles."),
    },
    # Proof 5 (plan §5b) — Solitaire, Classic Klondike, the first
    # LIVE drag test. The SAME live_chain composition as the two
    # profiles above, a different profile: the state is a
    # structured card board (tableau, foundations, stock,
    # waste), the input is a real mouse drag through the
    # existing drag_mouse tool (press -> move -> release), and
    # the verify is the Klondike rules plus re-observe. No chain
    # change, no new tool — the profile is data. The drag rule
    # from 9a (§2d) is enforced here, not just written in the
    # plan: a drag whose verify shows the card did NOT move
    # halts the session, never a second blind drag.
    "solitaire-klondike": {
        "id": "solitaire-klondike",
        "display_name": "Microsoft Solitaire Collection (Klondike)",
        # The game lives on the user's PC: the window is the
        # Collection's, and its title carries the game name.
        # The process names are the fallback for the pid lookup
        # only. FIELD-CHECK: confirm the process name(s) against
        # Task Manager on the real PC.
        "process_names": ("Solitaire.exe", "MicrosoftSolitaire.exe"),
        "window_title_match": "Solitaire",
        # VYUK never downloads or installs a game. Honest
        # prerequisite: the user installs it from the Store
        # first (free, ads remain — VYUK never pays to remove
        # them, and never clicks the remove-ads offer).
        "install_source": (
            "Microsoft Store — search 'Microsoft Solitaire "
            "Collection' (publisher Microsoft); free. Install it "
            "first and open Classic Klondike; VYUK never downloads "
            "or installs a game."),
        # Anti-cheat / ToS allowlist (plan §4j), decided at
        # profile time, never guessed at runtime. Classic
        # Klondike is single-player, no anti-cheat, no ranked
        # play, no other humans, no money. Daily Challenges /
        # Events with leaderboards are refused by the mode check
        # at session start (a non-Klondike board fails the read).
        "allowlist": {
            "tos_checked": True,
            "tos_date": "2026-12-04",
            "tos_clause": (
                "Microsoft Solitaire Collection — single-player "
                "Classic Klondike; no ranked play, no anti-cheat, "
                "no other humans, no money."),
            "checker": "Phase 9 Proof 5 (profile-time check)",
            "anti_cheat": "none in Classic Klondike",
            "modes_allowed": ("Classic Klondike",),
            "modes_refused": ("Daily Challenge", "Events"),
        },
        "window_mode": (
            "windowed — exclusive fullscreen is a refusal, and "
            "the game must be Classic Klondike with the board "
            "fully visible."),
        "calibration": {
            # Wave 4f (W-07, D-07): the production read IS the
            # vision reader now (_default_solitaire_read, over
            # the Phase 17 describe_image seam) — the board
            # comes off the live window's pixels and is
            # validated by solitaire_parse_board. The anchors
            # are the card screen points that read returns with
            # the board; a read without points for the move's
            # endpoints refuses the move before any drag.
            "anchors": {
                "points": ("tableau:<pile>:<index>",
                           "tableau:<pile>:top",
                           "tableau:<pile>:empty", "waste", "stock",
                           "foundation:<suit>"),
            },
            "confidence_threshold": 1.0,
            "on_failure": (
                "open Microsoft Solitaire Collection in Classic "
                "Klondike mode, with the board fully visible"),
        },
        "read": {
            "structured": {
                "tableau": "7 piles, bottom first, top last",
                "foundations": "one pile per suit, ascending "
                               "from the Ace",
                "stock": "face-down count",
                "waste": "face-up cards, top last",
            },
            "tolerance": 0,
            "sample": (
                "card rank/suit/face-up state read exactly from "
                "the structured board, never sampled from pixels; "
                "a face-down card carries no rank or suit — it is "
                "hidden state, never guessed"),
            "states": ("face-up card", "face-down (hidden) card",
                       "empty pile"),
        },
        "moves": {
            # Drags through the existing drag_mouse tool
            # (press -> move -> release, via the SendInput hub);
            # the stock draw / redeal is a left click through
            # click_anywhere's raw point rung (confirm-first:
            # the session confirm authorises the re-issue, only
            # inside the board rect). No VK/UIA/pywinauto path
            # for a game move, ever (plan §4h).
            "drag": {
                "tool": "drag_mouse",
                "input": "mouse drag (press -> move -> release)",
                "target": "card screen point -> drop screen point",
            },
            "draw": {
                "tool": "click_anywhere",
                "input": "mouse left click (by=point, after the user says yes)",
                "target": "stock screen point",
            },
            "redeal": {
                "tool": "click_anywhere",
                "input": "mouse left click (by=point, after the user says yes)",
                "target": "stock screen point",
            },
        },
        "solver": {
            "rules": ("foundation drags first, lowest rank first; "
                      "then tableau drags that uncover a face-down "
                      "card; then waste-to-tableau drags; then "
                      "tableau drags that uncover nothing; then "
                      "draw from the stock; then redeal the waste",),
            "frontier_limit": 7,
            "timeout_ms": 100,
            "safety": ("only a move the Klondike rules prove legal "
                       "— a move that would need to know a hidden "
                       "card is never built"),
        },
        "end_detection": {
            "win": "every foundation holds all 13 cards",
            "lose": "no legal drag, no stock draw, and no redeal",
            "mine_count": None,
        },
        "ambiguity_conditions": (
            "a card that cannot be read",
            "a face-down card a move would need to know",
            "no legal move that is not a repeat",
            "a drag the verify step shows did not move the card",
            "the board changed differently than predicted",
            "game window resized mid-session"),
        "input_channel": (
            "SendInput mouse drag via drag_mouse (press -> move "
            "-> release), and SendInput mouse click via "
            "click_anywhere point rung (stock draw / redeal)"),
        "probe": (
            "cursor move to a board-corner card point + read-back "
            "(no click, no drag — a probe must not spend a move); "
            "the first real drag is the live probe"),
        # A Klondike game takes tens of moves; the caps are sized
        # for that. The drag settle (below) is the card-animation
        # wait before the verify re-observe: measured, not
        # assumed — the headless proof records it in the move
        # total, and the field check owes the real number.
        "caps": {"max_moves": 200, "max_minutes": 30,
                 "max_sessions": 1},
        "settle_ms": 250,
        "start_extra": " (Classic Klondike)",
        "session_blurb": (
            "I'll drag one card at a time and verify every drag "
            "by re-reading the board — a drag that doesn't move "
            "the card stops the game, it never gets a blind "
            "second try."),
        "confirm_note": (
            "VYUK drags one card at a time, verifies every drag "
            "by re-reading the board, and never guesses a hidden "
            "card."),
    },
}

#: Mandatory profile fields (plan §4i). A profile missing any
#: field does not load.
_PROFILE_REQUIRED_FIELDS = (
    "id", "display_name", "process_names", "window_title_match",
    "install_source", "allowlist", "window_mode", "calibration",
    "read", "moves", "solver", "end_detection",
    "ambiguity_conditions", "input_channel", "probe", "caps",
)

_ALLOWLIST_REQUIRED_FIELDS = (
    "tos_checked", "tos_date", "tos_clause", "checker",
    "anti_cheat", "modes_allowed", "modes_refused",
)


def _validate_profile(profile) -> list:
    """Errors ("" = usable). A profile missing any mandatory
    field — or an allowlist without its ToS record — does not
    load, so a half-written profile can never play."""
    errors: list = []
    if not isinstance(profile, dict):
        return ["game profile must be a dict of profile data"]
    for field_name in _PROFILE_REQUIRED_FIELDS:
        if field_name not in profile or profile[field_name] in (
                None, "", (), []):
            errors.append(
                f"game profile is missing mandatory field "
                f"{field_name!r} — a profile without it does not load")
    allowlist = profile.get("allowlist")
    if isinstance(allowlist, dict):
        for field_name in _ALLOWLIST_REQUIRED_FIELDS:
            if field_name not in allowlist or allowlist[field_name] in (
                    None, "", (), []):
                errors.append(
                    "game profile allowlist is missing "
                    f"{field_name!r} — without the ToS record the "
                    "profile does not load")
        if allowlist.get("tos_checked") is not True:
            errors.append(
                "game profile allowlist has no confirmed ToS check "
                "— a profile without one does not load")
    if isinstance(profile.get("caps"), dict):
        for cap in ("max_moves", "max_minutes", "max_sessions"):
            value = profile["caps"].get(cap)
            if (not isinstance(value, int) or isinstance(value, bool)
                    or value < 1):
                errors.append(
                    f"game profile cap {cap!r} must be a positive "
                    f"integer (got {value!r})")
    return errors


def _get_profile(profile_id):
    """(profile, error): the validated profile for ``profile_id``,
    or (None, plain-words refusal) when there is none."""
    profile = GAME_PROFILES.get(profile_id)
    if profile is None:
        return None, (
            f"I don't have an approved profile for {profile_id!r}, "
            "so I won't play it — playing an unreviewed game "
            "risks your account.")
    errors = _validate_profile(profile)
    if errors:
        return None, (
            f"The {profile_id!r} profile is incomplete "
            f"({errors[0]}) — I won't play on a half-written profile.")
    return profile, ""


def validate_game_profiles() -> dict:
    """profile_id -> [errors] for every shipped profile ("" =
    usable). The test suite pins this empty."""
    return {pid: _validate_profile(profile)
            for pid, profile in GAME_PROFILES.items()}


# ---------------------------------------------------------------------------
# Typed / voice command matching (plan §6 Phase 9b).
#
# Deliberately conservative: "play music" must NEVER match (it
# is a music command), and a bare "play a game" is ambiguous
# with the parlour games, so it falls through to normal chat.
# Only an explicit on-screen request matches: Minesweeper by
# name, an on-screen game, or a named game that is refused by
# the allowlist (the refusal names the game and the reason).
# ---------------------------------------------------------------------------

#: Named games with no approved profile, refused by name when
#: asked for explicitly. Anything else falls through to normal
#: chat — a refusal must name a game the user actually asked
#: for, never a guess.
_REFUSED_GAME_NAMES = (
    "chess", "minecraft", "spider solitaire",
    "tetris", "sudoku", "hearts", "mahjong",
    "crossword", "snake", "pac-man", "pacman", "fortnite",
    "roblox", "mines",
    # NOTE: "2048" is NOT here — Proof 4 gave it an approved
    # profile ("2048-browser"), so "play 2048" starts a session
    # (see the 2048 branch of matches_game_play_command).
    # NOTE: "solitaire" is NOT here either — Proof 5 gave
    # Classic Klondike an approved profile
    # ("solitaire-klondike"), so "play solitaire" starts a
    # session. "spider solitaire" stays refused: it is a
    # different game with no profile.
    # NOTE: refused Minesweeper MODES (Daily Challenge,
    # Adventure, online) are caught earlier, in the
    # Minesweeper branch of matches_game_play_command — they
    # are the same game, not a different one.
)


def matches_game_play_command(text):
    """Parse a game-session command, or None.

    Returns ``{"action": "start"|"stop"|"status"|"refuse",
    "game": <profile id or raw name>, "reason": <str>}``. A
    "refuse" action is itself an answer (the typed hook posts
    it); anything this cannot parse returns None and the caller
    sends the turn normally. Never raises.
    """
    try:
        words = " ".join(str(text or "").lower().split())
    except Exception:  # noqa: BLE001 — unparseable text is not a command
        return None
    if not words:
        return None
    if words in ("stop playing", "stop the game",
                 "stop the minesweeper game", "stop playing minesweeper"):
        return {"action": "stop", "game": "minesweeper-classic",
                "reason": ""}
    if words in ("stop playing 2048", "stop the 2048 game"):
        return {"action": "stop", "game": "2048-browser",
                "reason": ""}
    if words in ("stop playing solitaire", "stop the solitaire game",
                 "stop playing klondike"):
        return {"action": "stop", "game": "solitaire-klondike",
                "reason": ""}
    if words in ("game status", "how's the game going",
                 "how is the game going", "how is the game",
                 "how's the game", "game update"):
        return {"action": "status", "game": "minesweeper-classic",
                "reason": ""}
    if "play" not in words:
        return None
    if "minesweeper" in words:
        # Refused modes of Minesweeper itself, checked BEFORE
        # the start: Daily Challenge / Adventure / online all
        # carry leaderboards or other players' scores, which
        # the profile never plays (§4j).
        if any(mode in words
               for mode in ("daily", "adventure", "online")):
            return {
                "action": "refuse", "game": "minesweeper",
                "reason": (
                    "I only play Minesweeper in Classic mode — "
                    "Daily Challenge, Adventure mode, and online "
                    "play have leaderboards or other players, "
                    "which I never play. Open Classic mode, "
                    "Beginner difficulty, and ask again.")}
        return {"action": "start", "game": "minesweeper-classic",
                "reason": ""}
    if words.startswith("play 2048") or words.startswith(
            "play a game of 2048"):
        # Proof 4: 2048 has an approved profile, so it starts —
        # it is not a refused name. "play 2048 in the browser"
        # is the same command; the profile already says browser.
        return {"action": "start", "game": "2048-browser",
                "reason": ""}
    if words.startswith("play solitaire") or words.startswith(
            "play a game of solitaire") or words.startswith(
            "play klondike"):
        # Proof 5: Classic Klondike has an approved profile, so
        # it starts — it is not a refused name. "play solitaire
        # classic" is the same command; the profile already says
        # Classic Klondike. Spider Solitaire stays refused (it
        # is caught by the refused-names branch below).
        return {"action": "start", "game": "solitaire-klondike",
                "reason": ""}
    if words.startswith("play a game on screen") or \
            words.startswith("play a game on my screen"):
        return {"action": "start", "game": "minesweeper-classic",
                "reason": ""}
    if words.startswith("play a game of ") or words.startswith("play "):
        rest = words[len("play a game of "):] if words.startswith(
            "play a game of ") else words[len("play "):]
        rest = rest.strip(" .!?,")
        for name in _REFUSED_GAME_NAMES:
            if rest == name or rest.startswith(name + " "):
                return {
                    "action": "refuse", "game": rest,
                    "reason": (
                        f"I don't have an approved profile for "
                        f"{rest}, so I won't play it — playing an "
                        "unreviewed game risks your account. The "
                        "games I can play on screen right now are "
                        "Minesweeper (Classic), 2048 (in the "
                        "browser), and Solitaire (Klondike).")}
        # A "play <something>" that is not Minesweeper and not a
        # known game name is not a game-session command — it may
        # be music, a parlour game, or chat. Fall through.
        return None
    return None

# ---------------------------------------------------------------------------
# Providers — the injectable seams. Every default is the real
# Windows seam, reached through a lazy import; tests override
# whichever seam they need with a fake. A provider returns a
# dict with "ok" (and "reason" on failure) unless noted.
# ---------------------------------------------------------------------------


def _pid_for_hwnd(hwnd):
    """The pid owning a window handle (Windows, ctypes
    GetWindowThreadProcessId), or None when it cannot be read.
    Never raises."""
    if not hwnd:
        return None
    # M1 (Mac catch-up): user32 exists only on Windows — refuse
    # outright on darwin instead of relying on the AttributeError
    # below. The psutil/tasklist fallback in _find_pid_by_name
    # is the portable path.
    import sys as _sys

    if _sys.platform != "win32":
        return None
    try:
        import ctypes

        pid = ctypes.c_ulong(0)
        ctypes.windll.user32.GetWindowThreadProcessId(
            int(hwnd), ctypes.byref(pid))
        return int(pid.value) or None
    except Exception:  # noqa: BLE001 — not Windows / no user32
        return None


def _find_pid_by_name(process_names):
    """One pid for a process name (psutil first, tasklist / /proc
    fallback — the core/tool_outcome.py pattern), or None.
    Never raises."""
    names = {str(n or "").strip().lower() for n in process_names}
    names = {n[:-4] if n.endswith(".exe") else n for n in names if n}
    if not names:
        return None
    try:
        import psutil as _psutil

        for proc in _psutil.process_iter(["name"]):
            try:
                name = str((proc.info or {}).get("name") or "")
            except Exception:  # noqa: BLE001 — died mid-scan
                continue
            stem = name.strip().lower()
            stem = stem[:-4] if stem.endswith(".exe") else stem
            if stem in names:
                return int(proc.pid)
    except Exception:  # noqa: BLE001 — no psutil, fall through
        pass
    try:
        import subprocess
        import sys

        if sys.platform.startswith("win"):
            for name in sorted(names):
                try:
                    completed = subprocess.run(
                        ["tasklist", "/FO", "CSV", "/NH", "/FI",
                         f"IMAGENAME eq {name}.exe"],
                        capture_output=True, text=True, timeout=15)
                except Exception:  # noqa: BLE001 — no tasklist
                    continue
                if completed.returncode != 0:
                    continue
                for line in (completed.stdout or "").splitlines():
                    parts = [p.strip('"') for p in line.split('","')]
                    if len(parts) >= 2 and parts[0].strip().lower() \
                            in (name, name + ".exe"):
                        try:
                            return int(parts[1])
                        except (TypeError, ValueError):
                            continue
        else:
            for entry in Path("/proc").iterdir():
                if not entry.name.isdigit():
                    continue
                try:
                    name = (entry / "comm").read_text(
                        encoding="utf-8", errors="replace").strip()
                except Exception:  # noqa: BLE001 — died mid-scan
                    continue
                if name.strip().lower() in names:
                    return int(entry.name)
    except Exception:  # noqa: BLE001 — no fallback probe
        pass
    return None


def _default_find_window(profile):
    """Find the game window by title: {"ok", "rect", "pid",
    "title"} or {"ok": False, "reason"}. Several matches is a
    refusal listing the candidates — never a silent first
    match (the window_control identify-first discipline).
    M3 (Mac catch-up): on darwin the list comes from the
    serving backend's enum_window_rects() — (hwnd, title,
    left, top, right, bottom) in true pixels, top-left
    origin — instead of pywinctl, which is Windows-only. The
    pid stays None there: the Mac window list carries no
    owner pid, and guessing one from the title would be a
    lie; the game driver only needs the rect + title."""
    try:
        from .platform import get_backend as _get_backend

        _backend = _get_backend()
    except Exception:  # noqa: BLE001 — no backend here
        _backend = None
    if _backend is not None and getattr(_backend, "name", "") == "darwin":
        try:
            rects = _backend.enum_window_rects()
        except Exception:  # noqa: BLE001 — unknown list
            rects = None
        if rects is not None:
            match = str(profile.get("window_title_match") or "").lower()
            hits = [(h, t, l, tp, r, b)
                    for (h, t, l, tp, r, b) in rects
                    if match and match in str(t or "").lower()]
            if not hits:
                return {"ok": False,
                        "reason": (
                            "the game window is not open — open "
                            f"{profile.get('display_name') or 'the game'} "
                            "in Classic mode, Beginner difficulty first.")}
            if len(hits) > 1:
                titles = ", ".join(repr(t) for _h, t, *_r in hits[:5])
                return {"ok": False,
                        "reason": (
                            "more than one window matches "
                            f"{profile.get('window_title_match')!r} ({titles}) "
                            "— close the extra ones so there is exactly "
                            "one game window.")}
            hwnd, title, left, top, right, bottom = hits[0]
            return {"ok": True, "rect": (left, top, right, bottom),
                    "pid": None, "title": str(title or "")}
        # rects None (unknown): fall through to the pywinctl
        # path below, which refuses honestly on Mac.
    from .desktop import pywinctl_wrapper as _pw

    listed = _pw.list_windows()
    if not listed.get("ok"):
        return {"ok": False,
                "reason": (
                    "I couldn't list the open windows "
                    f"({listed.get('reason') or 'unknown error'}) — "
                    "so I can't tell whether the game is open.")}
    match = str(profile.get("window_title_match") or "").lower()
    hits = [w for w in listed.get("windows") or []
            if match and match in str(w.get("title") or "").lower()]
    if not hits:
        return {"ok": False,
                "reason": (
                    "the game window is not open — open "
                    f"{profile.get('display_name') or 'the game'} "
                    "in Classic mode, Beginner difficulty first.")}
    if len(hits) > 1:
        titles = ", ".join(repr(w.get("title")) for w in hits[:5])
        return {"ok": False,
                "reason": (
                    "more than one window matches "
                    f"{profile.get('window_title_match')!r} ({titles}) "
                    "— close the extra ones so there is exactly "
                    "one game window.")}
    window = hits[0]
    rect = (int(window["left"]), int(window["top"]),
            int(window["left"]) + int(window["width"]),
            int(window["top"]) + int(window["height"]))
    return {"ok": True, "rect": rect,
            "pid": _pid_for_hwnd(window.get("handle")),
            "title": str(window.get("title") or "")}


def _default_providers():
    """The production provider table (lazy imports inside each
    seam, so importing this module never touches Win32)."""
    def _capture(rect):
        from .desktop.screen_capture import grab_virtual

        return grab_virtual(rect)

    def _capture_block():
        from .capture_guard import foreground_capture_block

        return foreground_capture_block()

    def _active_title():
        from .desktop import control_system

        return control_system.get_active_window()

    def _cursor_pos():
        from .desktop.cursor_input import _read_cursor_position

        return _read_cursor_position()

    def _move_cursor(x, y):
        from .desktop import control_input

        return control_input.mouse_control("move", x=int(x), y=int(y))

    def _integrity(pid):
        from .desktop import control_system

        return control_system.diagnose_input_blocked(pid)

    def _fence(x, y, rect):
        from .click_anywhere_tool import desktop_point_fence

        return desktop_point_fence(int(x), int(y), window_rect=rect)

    def _executor(tool, args):
        from .w8_wiring_funnel import funnel_tool_executor

        return funnel_tool_executor(tool, args)

    def _available_tools():
        from .w8_wiring_registry import live_tool_names

        return live_tool_names()

    return {
        "capture": _capture,
        "capture_block": _capture_block,
        "dom_read": _default_dom_read,
        "solitaire_read": _default_solitaire_read,
        "find_window": _default_find_window,
        "active_title": _active_title,
        "cursor_pos": _cursor_pos,
        "move_cursor": _move_cursor,
        "integrity": _integrity,
        "find_pid": _find_pid_by_name,
        "fence": _fence,
        "executor": _executor,
        "available_tools": _available_tools,
        "clock": time.monotonic,
    }


def _providers_with(overrides):
    """Defaults merged over with ``overrides`` (tests pass a
    partial table; production passes None)."""
    providers = _default_providers()
    if overrides:
        providers.update(overrides)
    return providers


def _board_hash(board) -> str:
    """Short hash of a parsed board — how the verify step
    detects a stale frame (verify grab pixel-identical to the
    pre-move frame = the move is unverified). Grids hash as
    joined rows; Solitaire boards hash as canonical JSON, so
    one function serves every profile."""
    if isinstance(board, dict):
        text = json.dumps(board, sort_keys=True, default=str)
    else:
        text = "|".join(",".join(str(cell) for cell in line)
                        for line in board or [])
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _read_observe_board(args, *, state, providers) -> dict:
    """The driver's ``observe_board`` read: capture guard first,
    then one fresh frame of the board rect, then parse it into
    the grid. Returns {"ok", "board_ok", "board", "board_hash",
    "capture_ms", "parse_ms", "geometry", "diff_ms",
    "changed_cells", "parse_mode"} — or {"ok": False,
    "board_ok": False, "reason"} on any failure. The geometry
    is calibrated once per session and cached in the state; a
    failed parse halts the chain with the reason (never a
    half-read board). Never raises.

    Phase 10a (D4/D6): the parse is diff-first — the frame is
    diffed against the last accepted frame (kept in
    ``state["last_frame"]`` with its board in
    ``state["last_board"]``; the builder's ``state["board"]``
    is never touched here) and only changed cells are
    re-classified; an unchanged board is carried over without
    classifying a single cell. A parse failure with cached
    geometry retries once after recalibrating from the
    last-known board neighbourhood (the board may have moved);
    the original failure is what is reported when that also
    fails. The verify re-read is the same fast loop on the
    board rect — the grab was already region-only, so the
    verify's saving is the diff + changed-cells parse."""
    profile = GAME_PROFILES[state["profile_id"]]
    clock = providers["clock"]
    try:
        block = providers["capture_block"]()
    except Exception as exc:  # noqa: BLE001 — a broken guard
        # fails closed: no capture without a working guard.
        return {"ok": False, "board_ok": False,
                "reason": f"the capture guard failed ({exc}) — "
                          "I stopped rather than capture blind."}
    if block:
        return {"ok": False, "board_ok": False, "reason": str(block)}
    rect = state.get("board_rect")
    if rect is None:
        return {"ok": False, "board_ok": False,
                "reason": "the session has no board rect — the "
                          "game window was never found."}
    try:
        from .screen_qa import (
            calibrate_grid, read_cell_grid, changed_cells,
            _frame_to_rgb_array)
    except Exception as exc:  # noqa: BLE001 — reader unavailable
        return {"ok": False, "board_ok": False,
                "reason": f"the board reader is unavailable ({exc})."}
    colour_map = profile["read"]["colour_map"]
    tolerance = float(profile["read"].get("tolerance", 20.0))
    anchors = profile["calibration"]["anchors"]
    capture_started = clock()
    try:
        frame = providers["capture"](rect)
    except Exception as exc:  # noqa: BLE001 — a failed grab
        return {"ok": False, "board_ok": False,
                "reason": f"the screen grab failed ({exc})."}
    capture_ms = (clock() - capture_started) * 1000.0
    if not isinstance(frame, dict) or not frame.get("ok", True):
        reason = ""
        if isinstance(frame, dict):
            reason = str(frame.get("reason") or "grab failed")
        return {"ok": False, "board_ok": False,
                "reason": f"the screen grab failed ({reason})."}
    geometry = state.get("geometry")
    fresh_geometry = geometry is None
    if geometry is None:
        try:
            calibrated = calibrate_grid(
                frame, anchors, colour_map=colour_map,
                tolerance=tolerance)
        except Exception as exc:  # noqa: BLE001 — calibration
            return {"ok": False, "board_ok": False,
                    "reason": f"board calibration failed ({exc})."}
        if not calibrated.get("ok"):
            return {"ok": False, "board_ok": False,
                    "reason": str(calibrated.get("reason") or
                                  "board calibration failed.")}
        geometry = calibrated["geometry"]
        state["geometry"] = geometry
        state["cell_size"] = geometry["cell_size"]
        state["origin"] = (int(rect[0]) + int(geometry["origin"][0]),
                           int(rect[1]) + int(geometry["origin"][1]))
    parse_started = clock()
    diff_ms = 0.0
    changed = None
    prev_board = state.get("last_board")
    prev_frame = state.get("last_frame")
    if prev_board is not None and prev_frame is not None:
        diff_started = clock()
        try:
            changed = changed_cells(frame, prev_frame, geometry)
        except Exception:  # noqa: BLE001 — an untrusted diff
            changed = None  # falls back to a full re-parse
        diff_ms = (clock() - diff_started) * 1000.0
    try:
        parsed = read_cell_grid(
            frame, geometry, colour_map, tolerance=tolerance,
            previous_board=prev_board if changed is not None else None,
            changed=changed)
    except Exception as exc:  # noqa: BLE001 — a failed parse
        return {"ok": False, "board_ok": False,
                "reason": f"the board parse failed ({exc})."}
    parse_ms = (clock() - parse_started) * 1000.0
    if not parsed.get("ok") and not fresh_geometry:
        # The board may have moved under the cached geometry:
        # recalibrate once from the last-known board
        # neighbourhood, then re-parse in full. A failure here
        # reports the ORIGINAL parse failure, never the
        # recalibration's.
        original_reason = str(parsed.get("reason") or
                              "the board could not be read.")
        try:
            hint = (geometry or {}).get("board_rect")
            recalibrated = calibrate_grid(
                frame, anchors, colour_map=colour_map,
                tolerance=tolerance, hint_rect=hint)
        except Exception:  # noqa: BLE001 — recalibration failed
            recalibrated = None
        if (isinstance(recalibrated, dict) and recalibrated.get("ok")
                and recalibrated.get("geometry") != geometry):
            geometry = recalibrated["geometry"]
            state["geometry"] = geometry
            state["cell_size"] = geometry["cell_size"]
            state["origin"] = (int(rect[0])
                               + int(geometry["origin"][0]),
                               int(rect[1])
                               + int(geometry["origin"][1]))
            try:
                parsed = read_cell_grid(
                    frame, geometry, colour_map, tolerance=tolerance)
            except Exception:  # noqa: BLE001 — re-parse failed
                parsed = {"ok": False}
            parse_ms = (clock() - parse_started) * 1000.0
            if parsed.get("ok"):
                changed = None
                diff_ms = 0.0
            else:
                return {"ok": False, "board_ok": False,
                        "reason": original_reason,
                        "capture_ms": round(capture_ms, 1),
                        "parse_ms": round(parse_ms, 1),
                        "diff_ms": round(diff_ms, 1),
                        "parse_mode": "full"}
        else:
            return {"ok": False, "board_ok": False,
                    "reason": original_reason,
                    "capture_ms": round(capture_ms, 1),
                    "parse_ms": round(parse_ms, 1),
                    "diff_ms": round(diff_ms, 1),
                    "parse_mode": "full"}
    if not parsed.get("ok"):
        return {"ok": False, "board_ok": False,
                "reason": str(parsed.get("reason") or
                              "the board could not be read."),
                "capture_ms": round(capture_ms, 1),
                "parse_ms": round(parse_ms, 1),
                "diff_ms": round(diff_ms, 1),
                "parse_mode": "full"}
    board = parsed["board"]
    try:
        state["last_frame"] = _frame_to_rgb_array(frame)
    except Exception:  # noqa: BLE001 — an unreadable frame is
        state["last_frame"] = None  # simply uncached next time
    state["last_board"] = board
    return {"ok": True, "board_ok": True, "board": board,
            "board_hash": _board_hash(board),
            "capture_ms": round(capture_ms, 1),
            "parse_ms": round(parse_ms, 1),
            "diff_ms": round(diff_ms, 1),
            "changed_cells": len(changed) if changed is not None
                           else None,
            "parse_mode": parsed.get("parse_mode", "full"),
            "geometry": geometry}


#: The 2048 tile read, as one page.evaluate call on the live
#: page (play2048.co markup): every tile carries its value and
#: its position in its classes — "tile tile-4
#: tile-position-2-3" is a 4 in column 2, row 3 (1-based). The
#: score is the score container's first text node; the
#: game-over / game-won flags are the message div's classes.
#: The driver uses the grid for end detection, not these flags
#: — they are secondary signals, exactly like Minesweeper's
#: mine counter and timer (§5a).
_TILES_JS = r"""
() => {
  const tiles = [];
  document.querySelectorAll('.tile-container .tile').forEach(el => {
    const cls = el.className || '';
    const vm = cls.match(/tile-(\d+)/);
    const pm = cls.match(/tile-position-(\d+)-(\d+)/);
    if (vm && pm) {
      tiles.push({value: parseInt(vm[1], 10),
                  col: parseInt(pm[1], 10),
                  row: parseInt(pm[2], 10)});
    }
  });
  const scoreEl = document.querySelector('.score-container');
  const score = scoreEl
    ? parseInt(((scoreEl.childNodes[0] || {}).textContent || '0'), 10) || 0
    : 0;
  return {tiles: tiles, score: score,
          over: !!document.querySelector('.game-over'),
          won: !!document.querySelector('.game-won')};
}
"""


# ---------------------------------------------------------------------------
# Wave 4f (W-07) — the Solitaire card reader, over the Phase 17
# vision seam (core/vision_backend.py:describe_image).
#
# The production read, in order: capture guard, find the
# Collection window, grab its pixels, ask the vision seam to
# read the board as JSON, validate the board with
# solitaire_parse_board (a misread board is refused whole,
# never played on), and compute the card screen points from
# the window rect with the fixed Klondike layout below.
#
# The layout fractions are the Collection's default window
# geometry (7 tableau columns; stock + waste + 4 foundations
# across the top row, suits left-to-right H, D, C, S). They
# are a FIELD-CHECK item on the real PC: if the Collection
# lays its piles out differently at the owner's window size,
# the points — never the board — are what mis-drag, and the
# chain's verify-after-drag halts the session on the first
# wrong drag instead of playing on.
#
# The reader never guesses a card: a "?" label, a missing
# pile, a duplicate card, or a VLM answer that is not the
# asked JSON all refuse the board whole. A face-down card
# carries no identity (parse enforces it).
# ---------------------------------------------------------------------------

#: Test seam (the Phase 20 _PHASE20_INJECT pattern): tests
#: supply {"capture": fn(rect) -> frame dict, "describe":
#: fn(image_bytes, question) -> describe_image result,
#: "find_window": fn(profile) -> _default_find_window result}.
#: Production leaves it empty.
_SOLITAIRE_VISION_INJECT: dict = {}

#: One card label in the VLM's JSON board: rank + suit
#: ("AH", "10D", "QS"); "?" is an unreadable face-up card.
_SOLITAIRE_LABEL_RE = re.compile(r"^(A|K|Q|J|10|[2-9])([HDCS])$")

_SOLITAIRE_RANK_NUMBERS = {"A": 1, "J": 11, "Q": 12, "K": 13}

#: The VLM is asked for JSON only — no prose, so the parse
#: below can find the board without guessing at sentences.
_SOLITAIRE_READ_PROMPT = (
    "Read this Microsoft Solitaire Collection Classic Klondike "
    "board. Answer with JSON ONLY, no other text, in exactly "
    "this shape: {\"tableau\": [[\"KH\", \"7D\", null], [], [], [], "
    "[], [], []], \"foundations\": {\"H\": [], \"D\": [], \"C\": [], "
    "\"S\": []}, \"stock\": 24, \"waste\": [\"5C\"]}. Tableau has "
    "exactly 7 piles, bottom card first, top card last; a "
    "face-down card is null; a face-up card is its rank and "
    "suit (\"AH\", \"10D\", \"QS\", \"2C\"). Foundations are one pile "
    "per suit, ascending from the Ace, empty when empty. Stock "
    "is the face-down count. Waste is the face-up cards, top "
    "last. If you cannot read a face-up card, write \"?\" for "
    "it — never guess its rank or suit."
)

#: Klondike layout as fractions of the game window rect
#: (left, top, right, bottom). Top row: stock, waste, then
#: the four foundations. Tableau: 7 columns, first card row
#: below the top row, overlapped cards stepping down.
_SOLITAIRE_LAYOUT = {
    "top_y": 0.10,
    "stock_x": 0.5 / 7.0,
    "waste_x": 1.5 / 7.0,
    "foundation_x": {"H": 3.5 / 7.0, "D": 4.5 / 7.0,
                     "C": 5.5 / 7.0, "S": 6.5 / 7.0},
    "tableau_y": 0.30,
    "tableau_step_y": 0.055,
}


def _solitaire_frame_to_png(frame) -> bytes | None:
    """A grab_virtual frame dict -> PNG bytes for the vision
    seam, or None when the frame has no pixels / Pillow is
    missing. Never raises."""
    try:
        arr = (frame or {}).get("frame")
        if arr is None:
            return None
        from io import BytesIO

        from PIL import Image

        image = Image.fromarray(arr.astype("uint8"), "RGB")
        buf = BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:  # noqa: BLE001 — no pixels, no read
        return None


def _solitaire_label_to_card(label):
    """One VLM label -> a parse-board card dict, or None when
    the label is not a card at all. None (JSON null) is a
    face-down card: identity-free by construction. "?" is an
    unreadable face-up card — None here too, and the caller
    refuses the board on it instead of guessing."""
    if label is None:
        return {"rank": None, "suit": None, "face_up": False}
    if not isinstance(label, str):
        return None
    match = _SOLITAIRE_LABEL_RE.match(label.strip().upper())
    if not match:
        return None
    rank_text, suit = match.group(1), match.group(2)
    rank = _SOLITAIRE_RANK_NUMBERS.get(rank_text)
    if rank is None:
        try:
            rank = int(rank_text)
        except ValueError:
            return None
    return {"rank": rank, "suit": suit, "face_up": True}


def _solitaire_board_from_json(text):
    """The VLM's JSON text -> a solitaire_parse_board board
    dict, or (None, reason). The JSON must hold exactly the
    asked shape; anything else — prose, a missing pile, a
    "?" card, a bad label — refuses with the reason, never a
    partial board."""
    if not isinstance(text, str) or not text.strip():
        return None, "the card reader came back empty."
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None, ("the card reader did not answer in JSON — "
                      "no board to read.")
    try:
        data = json.loads(text[start:end + 1])
    except ValueError as exc:
        return None, ("the card reader's answer was not readable "
                      f"JSON ({exc}) — no board to read.")
    if not isinstance(data, dict):
        return None, "the card reader's answer was not a board."
    tableau_raw = data.get("tableau")
    foundations_raw = data.get("foundations")
    stock = data.get("stock")
    waste_raw = data.get("waste")
    if (not isinstance(tableau_raw, list) or len(tableau_raw) != 7
            or not all(isinstance(p, list) for p in tableau_raw)):
        return None, ("the card reader's board does not have 7 "
                      "tableau piles — the read misread the board.")
    if (not isinstance(foundations_raw, dict)
            or set(foundations_raw) != {"H", "D", "C", "S"}
            or not all(isinstance(p, list)
                       for p in foundations_raw.values())):
        return None, ("the card reader's board does not have 4 "
                      "foundation piles — the read misread the board.")
    if (not isinstance(stock, int) or isinstance(stock, bool)
            or stock < 0):
        return None, ("the card reader's stock count came back "
                      f"{stock!r} — the read misread the board.")
    if not isinstance(waste_raw, list):
        return None, ("the card reader's waste pile came back "
                      "unreadable.")
    tableau = []
    for pile_index, pile_raw in enumerate(tableau_raw):
        pile = []
        for label in pile_raw:
            if isinstance(label, str) and label.strip() == "?":
                return None, (
                    "a card in tableau pile %d could not be read — "
                    "the board is unreadable, so I stopped rather "
                    "than play on a guessed board." % (pile_index + 1))
            card = _solitaire_label_to_card(label)
            if card is None:
                return None, (
                    "a card in tableau pile %d came back as %r, "
                    "which is not a card — the read misread the "
                    "board." % (pile_index + 1, label))
            pile.append(card)
        tableau.append(pile)
    foundations = {}
    for suit, pile_raw in foundations_raw.items():
        pile = []
        for label in pile_raw:
            if isinstance(label, str) and label.strip() == "?":
                return None, (
                    "a card in the %s foundation could not be read "
                    "— the board is unreadable." % suit)
            card = _solitaire_label_to_card(label)
            if card is None or not card.get("face_up"):
                return None, (
                    "a card in the %s foundation came back as %r, "
                    "which is not a face-up card — the read misread "
                    "the board." % (suit, label))
            pile.append(card)
        foundations[suit] = pile
    waste = []
    for label in waste_raw:
        if isinstance(label, str) and label.strip() == "?":
            return None, ("a card in the waste pile could not be "
                          "read — the board is unreadable.")
        card = _solitaire_label_to_card(label)
        if card is None or not card.get("face_up"):
            return None, (
                "a card in the waste pile came back as %r, which is "
                "not a face-up card — the read misread the board."
                % (label,))
        waste.append(card)
    return {"tableau": tableau, "foundations": foundations,
            "stock": stock, "waste": waste}, ""


def _solitaire_points_for_board(rect, board):
    """Card screen points for a validated board, from the
    window rect and the fixed Klondike layout: the same keys
    the headless proof's layout_points returns
    ("tableau:<pile>:<index>" / ":top" / ":empty", "waste",
    "stock", "foundation:<suit>")."""
    left, top, right, bottom = (int(v) for v in rect)
    width = max(1, right - left)
    height = max(1, bottom - top)
    layout = _SOLITAIRE_LAYOUT
    top_y = top + int(layout["top_y"] * height)
    points = {
        "stock": (left + int(layout["stock_x"] * width), top_y),
        "waste": (left + int(layout["waste_x"] * width), top_y),
    }
    for suit, frac in layout["foundation_x"].items():
        points["foundation:%s" % suit] = (
            left + int(frac * width), top_y)
    tableau_y = top + int(layout["tableau_y"] * height)
    step = int(layout["tableau_step_y"] * height)
    for pile_index, pile in enumerate(board.get("tableau") or []):
        col_x = left + int(((pile_index + 0.5) / 7.0) * width)
        if not pile:
            points["tableau:%d:empty" % pile_index] = (
                col_x, tableau_y)
            continue
        for card_index in range(len(pile)):
            points["tableau:%d:%d" % (pile_index, card_index)] = (
                col_x, tableau_y + card_index * step)
        points["tableau:%d:top" % pile_index] = (
            col_x, tableau_y + (len(pile) - 1) * step)
    return points


def _default_solitaire_read():
    """The production Solitaire read (Wave 4f, W-07, owner
    decision D-07): the board off the live Collection window
    through the Phase 17 vision seam — capture the window,
    describe_image reads the cards as JSON, the board is
    validated by solitaire_parse_board, and the card screen
    points come from the window rect and the fixed Klondike
    layout. Any step that cannot be done refuses honestly
    with the reason, and the session refuses to start, rather
    than play on a guessed board. The headless proof supplies
    its own ``solitaire_read`` provider (the simulated board,
    in the exact shape this reader returns); a real reader
    plugs into this same provider with no chain change. Never
    raises."""
    try:
        from .capture_guard import foreground_capture_block
    except Exception as exc:  # noqa: BLE001 — no guard, no read
        return {"ok": False,
                "reason": f"the capture guard is unavailable ({exc})."}
    try:
        if (block := foreground_capture_block()) is not None:
            return {"ok": False, "board_ok": False,
                    "reason": str(block)}
    except Exception as exc:  # noqa: BLE001 — a broken guard
        return {"ok": False,
                "reason": f"the capture guard failed ({exc}) — "
                          "I stopped rather than read blind."}
    profile = GAME_PROFILES.get("solitaire-klondike") or {}
    try:
        if "find_window" in _SOLITAIRE_VISION_INJECT:
            found = _SOLITAIRE_VISION_INJECT["find_window"](profile)
        else:
            found = _default_find_window(profile)
    except Exception as exc:  # noqa: BLE001 — no window, no read
        return {"ok": False,
                "reason": ("I couldn't list the open windows "
                           f"({exc}) — so I can't tell whether "
                           "Solitaire is open.")}
    if not isinstance(found, dict) or not found.get("ok"):
        reason = ""
        if isinstance(found, dict):
            reason = str(found.get("reason") or "")
        return {"ok": False,
                "reason": reason or (
                    "the Solitaire window is not open — open "
                    "Microsoft Solitaire Collection in Classic "
                    "Klondike, with the board fully visible.")}
    rect = found.get("rect")
    try:
        if "capture" in _SOLITAIRE_VISION_INJECT:
            frame = _SOLITAIRE_VISION_INJECT["capture"](rect)
        else:
            from .desktop.screen_capture import grab_virtual

            frame = grab_virtual(rect)
    except Exception as exc:  # noqa: BLE001 — no pixels, no read
        return {"ok": False,
                "reason": f"capturing the Solitaire window failed ({exc})."}
    if not isinstance(frame, dict) or not frame.get("ok"):
        reason = ""
        if isinstance(frame, dict):
            reason = str(frame.get("reason") or "")
        return {"ok": False,
                "reason": reason or "capturing the Solitaire window failed."}
    image_bytes = _solitaire_frame_to_png(frame)
    if not image_bytes:
        return {"ok": False,
                "reason": ("I captured the Solitaire window but "
                           "couldn't turn it into an image to read — "
                           "the image library isn't available.")}
    ocr_text = ""
    try:
        from .screen_qa import _default_ocr

        ocr_text, _note = _default_ocr(image_bytes)
    except Exception:  # noqa: BLE001 — OCR is best-effort here;
        ocr_text = ""  # the VLM read is the reader, OCR only grounds it
    try:
        if "describe" in _SOLITAIRE_VISION_INJECT:
            described = _SOLITAIRE_VISION_INJECT["describe"](
                image_bytes, _SOLITAIRE_READ_PROMPT)
        else:
            from .vision_backend import describe_image

            described = describe_image(
                image_bytes, _SOLITAIRE_READ_PROMPT, kind="generic",
                ocr_text=ocr_text)
    except Exception as exc:  # noqa: BLE001 — vision failed
        return {"ok": False,
                "reason": f"the card reader failed ({exc})."}
    if not isinstance(described, dict) or not described.get("ok"):
        reason = ""
        detail = ""
        if isinstance(described, dict):
            reason = str(described.get("reason") or "")
            detail = str(described.get("detail") or "")
        return {"ok": False,
                "reason": ("the card reader couldn't read the board"
                           + (f" ({reason})" if reason else "")
                           + (f" — {detail}" if detail else "")
                           + ".")}
    board, parse_reason = _solitaire_board_from_json(
        str(described.get("text") or ""))
    if board is None:
        return {"ok": False, "reason": parse_reason}
    parsed = solitaire_parse_board(board)
    if not parsed.get("ok"):
        return {"ok": False,
                "reason": str(parsed.get("reason") or
                            "the Solitaire board could not be read.")}
    board = parsed["board"]
    points = _solitaire_points_for_board(rect, board)
    return {"ok": True, "board": board, "points": points}


def _default_dom_read():
    """The production DOM read: the 2048 tile set off the live
    page through the existing browser route (Playwright
    page.evaluate — the same route browser_read uses), or
    {"ok": False, "reason"} when no browser is connected or
    the read fails. Never raises."""
    try:
        from .desktop.browser_session import (
            _active_page, _need_connection)
    except Exception as exc:  # noqa: BLE001 — no browser route
        return {"ok": False,
                "reason": f"the browser route is unavailable ({exc})."}
    try:
        if (msg := _need_connection()) is not None:
            return {"ok": False, "reason": str(msg)}
        page = _active_page()
    except Exception as exc:  # noqa: BLE001 — no live page
        return {"ok": False,
                "reason": f"no browser page is connected ({exc}) — "
                          "open 2048 in your browser first."}
    if page is None:
        return {"ok": False,
                "reason": "no browser page is connected — open 2048 "
                          "in your browser first."}
    try:
        data = page.evaluate(_TILES_JS)
    except Exception as exc:  # noqa: BLE001 — the read itself failed
        return {"ok": False,
                "reason": f"reading the 2048 tiles failed ({exc})."}
    if not isinstance(data, dict):
        return {"ok": False,
                "reason": "the 2048 tile read came back empty."}
    return {"ok": True, "tiles": data.get("tiles") or [],
            "score": data.get("score") or 0,
            "over": bool(data.get("over")),
            "won": bool(data.get("won"))}


def _read_observe_2048(args, *, state, providers) -> dict:
    """The driver's ``observe_board`` read for the 2048 profile:
    capture guard first, then one DOM read of the tile set,
    then parse it into the 4x4 grid. Returns the SAME shape as
    the pixel observe ({"ok", "board_ok", "board",
    "board_hash", "capture_ms", "parse_ms", "geometry"}) so the
    turn builder, the timings, and the ledger never know which
    reader ran — "capture_ms" here is the DOM read time, and
    "parse_ms" the tile-set validation time. An unreadable or
    inconsistent tile set fails the whole board (never a
    half-read grid) and halts the chain with the reason.
    Never raises."""
    profile = GAME_PROFILES[state["profile_id"]]
    clock = providers["clock"]
    try:
        block = providers["capture_block"]()
    except Exception as exc:  # noqa: BLE001 — a broken guard
        return {"ok": False, "board_ok": False,
                "reason": f"the capture guard failed ({exc}) — "
                          "I stopped rather than read blind."}
    if block:
        return {"ok": False, "board_ok": False, "reason": str(block)}
    read_started = clock()
    try:
        dom = providers["dom_read"]()
    except Exception as exc:  # noqa: BLE001 — a failed DOM read
        return {"ok": False, "board_ok": False,
                "reason": f"reading the 2048 tiles failed ({exc})."}
    read_ms = (clock() - read_started) * 1000.0
    if not isinstance(dom, dict) or not dom.get("ok", True):
        reason = ""
        if isinstance(dom, dict):
            reason = str(dom.get("reason") or "DOM read failed")
        return {"ok": False, "board_ok": False,
                "reason": f"reading the 2048 tiles failed ({reason}).",
                "capture_ms": round(read_ms, 1), "parse_ms": 0.0}
    parse_started = clock()
    parsed = two048_parse_tiles(dom.get("tiles") or [])
    parse_ms = (clock() - parse_started) * 1000.0
    if not parsed.get("ok"):
        return {"ok": False, "board_ok": False,
                "reason": str(parsed.get("reason") or
                              "the 2048 tiles could not be read."),
                "capture_ms": round(read_ms, 1),
                "parse_ms": round(parse_ms, 1)}
    board = parsed["board"]
    geometry = {"kind": "dom", "rows": 4, "cols": 4}
    state["geometry"] = geometry
    return {"ok": True, "board_ok": True, "board": board,
            "board_hash": _board_hash(board),
            "capture_ms": round(read_ms, 1),
            "parse_ms": round(parse_ms, 1),
            "geometry": geometry,
            "score": dom.get("score") or 0}


def _read_observe_solitaire(args, *, state, providers) -> dict:
    """The driver's ``observe_board`` read for the Solitaire
    profile: capture guard first, then one structured board
    read from the ``solitaire_read`` provider, then parse it
    into the validated board. Returns the SAME shape as the
    pixel and DOM observes ({"ok", "board_ok", "board",
    "board_hash", "capture_ms", "parse_ms", "geometry"}) so
    the turn builder, the timings, and the ledger never know
    which reader ran — "capture_ms" here is the structured
    read time, and "parse_ms" the validation time. The read
    also returns the card screen points, which the state keeps
    as ``card_points``: the decide step maps a move's from/to
    locations to points through them, and a move whose
    endpoint has no point is refused before any drag. An
    unreadable board fails whole (never half-read) and halts
    the chain with the reason. Never raises."""
    clock = providers["clock"]
    try:
        block = providers["capture_block"]()
    except Exception as exc:  # noqa: BLE001 — a broken guard
        return {"ok": False, "board_ok": False,
                "reason": f"the capture guard failed ({exc}) — "
                          "I stopped rather than read blind."}
    if block:
        return {"ok": False, "board_ok": False, "reason": str(block)}
    read_started = clock()
    try:
        data = providers["solitaire_read"]()
    except Exception as exc:  # noqa: BLE001 — a failed read
        return {"ok": False, "board_ok": False,
                "reason": f"reading the Solitaire board failed ({exc})."}
    read_ms = (clock() - read_started) * 1000.0
    if not isinstance(data, dict) or not data.get("ok", True):
        reason = ""
        if isinstance(data, dict):
            reason = str(data.get("reason") or "Solitaire read failed")
        return {"ok": False, "board_ok": False,
                "reason": f"reading the Solitaire board failed "
                          f"({reason}).",
                "capture_ms": round(read_ms, 1), "parse_ms": 0.0}
    parse_started = clock()
    parsed = solitaire_parse_board(data.get("board"))
    parse_ms = (clock() - parse_started) * 1000.0
    if not parsed.get("ok"):
        return {"ok": False, "board_ok": False,
                "reason": str(parsed.get("reason") or
                              "the Solitaire board could not be read."),
                "capture_ms": round(read_ms, 1),
                "parse_ms": round(parse_ms, 1)}
    board = parsed["board"]
    points = data.get("points") or {}
    if not isinstance(points, dict):
        return {"ok": False, "board_ok": False,
                "reason": ("the Solitaire read came back without "
                           "card screen points — without them no "
                           "drag has a target, so I stopped."),
                "capture_ms": round(read_ms, 1),
                "parse_ms": round(parse_ms, 1)}
    state["card_points"] = points
    geometry = {"kind": "solitaire", "piles": 7}
    state["geometry"] = geometry
    return {"ok": True, "board_ok": True, "board": board,
            "board_hash": _board_hash(board),
            "capture_ms": round(read_ms, 1),
            "parse_ms": round(parse_ms, 1),
            "geometry": geometry}


def _read_observe(args, *, state, providers) -> dict:
    """The driver's ``observe_board`` read, dispatched by
    profile: pixels for Minesweeper, the DOM for 2048, the
    structured board for Solitaire. All return the same shape,
    so the chain never knows which reader ran."""
    if state.get("profile_id") == "2048-browser":
        return _read_observe_2048(args, state=state,
                                  providers=providers)
    if state.get("profile_id") == "solitaire-klondike":
        return _read_observe_solitaire(args, state=state,
                                       providers=providers)
    return _read_observe_board(args, state=state, providers=providers)


def _cell_screen_point(state, row: int, col: int):
    """(x, y) screen point for a cell centre, or None when the
    cell is outside the calibrated geometry."""
    from .screen_qa import cell_centre

    geometry = state.get("geometry")
    if geometry is None:
        return None
    centre = cell_centre(geometry, row, col)
    if centre is None:
        return None
    rect = state.get("board_rect") or (0, 0, 0, 0)
    return (int(rect[0]) + int(centre[0]),
            int(rect[1]) + int(centre[1]))


def _verify_flood_closure(before, after, row, col):
    """(ok, reason): did a 0-click change EXACTLY its flood
    closure — the clicked cell plus every covered neighbour of
    the connected blank region it opens? Pure logic.

    A 0-click in Minesweeper opens the whole connected blank
    region and its bordering numbers, so "no other cell
    changed" is the wrong prediction for it: the predicted
    change is the flood closure, computed from the after board
    (the region is the 0-cells reachable from the clicked cell
    by stepping through 0-cells). Every other changed cell
    must be a covered cell that became revealed, and must sit
    next to the clicked cell or a region 0 — anything else (a
    flag, a value change on an already-revealed cell, a change
    far from the flood) is not the predicted change. One
    honest limit: a covered neighbour of the region that stays
    covered is a mine in the real game and a missed reveal in
    a misread — the two look identical here, so this check
    cannot tell them apart; the solver's consistency gate is
    what catches a misread later."""
    rows = len(after)
    cols = len(after[0]) if rows else 0

    def _neighbours(r, c):
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                if dr == 0 and dc == 0:
                    continue
                nr, nc = r + dr, c + dc
                if 0 <= nr < rows and 0 <= nc < cols:
                    yield nr, nc

    region = {(row, col)}
    stack = [(row, col)]
    while stack:
        cr, cc = stack.pop()
        for nr, nc in _neighbours(cr, cc):
            if ((nr, nc) not in region
                    and after[nr][nc] == "revealed 0"):
                region.add((nr, nc))
                stack.append((nr, nc))
    allowed = set()
    for cr, cc in region:
        allowed.update(_neighbours(cr, cc))
    allowed.discard((row, col))
    for r, line in enumerate(after):
        for c, value in enumerate(line):
            if (r, c) == (row, col) or value == before[r][c]:
                continue
            if (before[r][c] != "covered"
                    or not (isinstance(value, str)
                            and value.startswith("revealed "))):
                return False, (
                    "the board changed in a way I didn't predict "
                    f"— cell (row {r + 1}, column {c + 1}) changed "
                    f"from {before[r][c]!r} to {value!r}, which is "
                    "not part of the 0-click's flood")
            if (r, c) not in allowed:
                return False, (
                    "the board changed in a way I didn't predict "
                    f"— cell (row {r + 1}, column {c + 1}) changed "
                    f"from {before[r][c]!r} to {value!r}, outside "
                    "the 0-click's flood region")
    return True, ""


def _verify_move_predicted(state, before, after):
    """(ok, reason): did the board change EXACTLY as the last
    move predicted — the clicked cell changed to its predicted
    value AND no other cell changed? The clicked cell's new
    value for a reveal is any revealed number (the solver does
    not know which); for a flag it must be "flagged". A 0-click
    is the one exception to "no other cell changed": it opens
    its flood closure, so its predicted change is the closure
    (see _verify_flood_closure) — a numbered reveal or a flag
    still changes exactly one cell. A board hash identical to
    the pre-move board means the game ignored the input. Pure
    logic, no tool call."""
    move = state.get("last_move") or {}
    row, col = move.get("row"), move.get("col")
    action = move.get("action")
    if row is None or col is None or action not in ("reveal", "flag"):
        return False, "no outstanding move to verify against"
    if _board_hash(before) == _board_hash(after):
        return False, (
            "the board did not change after the click — the game "
            "did not respond to it (stale frame, or the game "
            "ignored the input)")
    try:
        new_value = after[row][col]
        old_value = before[row][col]
    except (IndexError, TypeError):
        return False, "the board changed shape mid-move"
    if action == "reveal":
        if not (isinstance(new_value, str)
                and new_value.startswith("revealed ")):
            return False, (
                f"cell (row {row + 1}, column {col + 1}) did not "
                f"reveal as predicted — it went from {old_value!r} "
                f"to {new_value!r}")
        if new_value == "revealed 0":
            return _verify_flood_closure(before, after, row, col)
    else:
        if new_value != "flagged":
            return False, (
                f"cell (row {row + 1}, column {col + 1}) did not "
                f"flag as predicted — it went from {old_value!r} "
                f"to {new_value!r}")
    for r, line in enumerate(after):
        for c, value in enumerate(line):
            if (r, c) != (row, col) and value != before[r][c]:
                return False, (
                    "the board changed in a way I didn't predict — "
                    f"cell (row {r + 1}, column {c + 1}) changed "
                    f"from {before[r][c]!r} to {value!r} too")
    return True, ""

# ---------------------------------------------------------------------------
# The session driver (plan §4g). One session at a time, on a worker
# thread, never the GUI thread.
# ---------------------------------------------------------------------------

_SESSION_LOCK = threading.Lock()
_SESSION = {"state": None, "last_summary": ""}


def _new_chain_state(profile, found, session_id) -> dict:
    """A fresh ChainState (plan §4b) for one session."""
    return {
        "profile_id": profile["id"],
        "session_id": session_id,
        "board_rect": found["rect"],
        "cell_size": 0,
        "origin": (0, 0),
        "geometry": None,
        "board": [],
        "board_hash": "",
        "moves_played": 0,
        "moves": [],
        "started_at_monotonic": time.monotonic(),
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ended_at": "",
        "last_move": None,
        "last_observe": None,
        "timings": [],
        "halt_reason": None,
        "outcome": None,
        "stop_requested": False,
        "transcript": [],
        "turn": 0,
        "act_retries": 0,
        "card_points": {},
        "_redeal_used": False,
        "window_rect": found["rect"],
        "window_title": found.get("title", ""),
        "last_cursor": None,
        "_phase": "observe",
        "_move_verified": False,
        "_end_status": None,
        "_decide_ms": 0.0,
        "_decide_log": [],
    }


def _stop_requested(state, providers) -> bool:
    """The stop predicate, checked before every step: the
    session's own flag, the failsafe stop-flag file, or a
    tripped failsafe (the Home Stop button trips it). Never
    raises — a broken check reads as stopped, never as clear."""
    if state.get("stop_requested"):
        return True
    try:
        from .failsafe import stop_flag_present, tripped

        return bool(stop_flag_present() or tripped())
    except Exception:  # noqa: BLE001 — fail closed toward stop
        return True


def _pre_turn_gate(state, providers, profile):
    """(kind, reason): the pre-turn gate (plan §4g). None means
    pass. kind "halt" ends the session as a halt; kind "end"
    ends it cleanly (a cap reached is a summary, not an error).
    A trip halts the session, it never builds a step."""
    if _stop_requested(state, providers):
        return "halt", "stopped by the user"
    try:
        active = providers["active_title"]()
    except Exception as exc:  # noqa: BLE001 — an unreadable
        return "halt", (f"could not read the foreground window "
                        f"({exc}) — I stopped rather than click "
                        "into an unknown window")
    match = str(profile.get("window_title_match") or "").lower()
    if match and match not in str(active or "").lower():
        return "halt", (
            "the game window lost focus — I stopped rather than "
            "click into another window")
    caps = profile.get("caps") or {}
    if state["moves_played"] >= int(caps.get("max_moves", 100)):
        return "end", (
            f"move cap reached ({caps.get('max_moves', 100)} moves)")
    elapsed = providers["clock"]() - state["started_at_monotonic"]
    if elapsed >= int(caps.get("max_minutes", 30)) * 60:
        return "end", (
            f"time cap reached ({caps.get('max_minutes', 30)} minutes)")
    try:
        block = providers["capture_block"]()
    except Exception as exc:  # noqa: BLE001 — a broken guard
        return "halt", (f"the capture guard failed ({exc}) — I "
                        "stopped rather than capture blind.")
    if block:
        return "halt", str(block)
    last_cursor = state.get("last_cursor")
    if last_cursor is not None:
        try:
            current = providers["cursor_pos"]()
        except Exception:  # noqa: BLE001 — an unreadable cursor
            current = None
        if current is not None:
            try:
                moved = (abs(int(current[0]) - int(last_cursor[0])) > 2
                         or abs(int(current[1]) - int(last_cursor[1])) > 2)
            except (TypeError, ValueError, IndexError):
                moved = False
            if moved:
                return "halt", (
                    "you moved the mouse — I paused; say resume or "
                    "stop")
    return None, ""


def _observe_step(state):
    """The observe read step (step 1 of a turn)."""
    return {"read": "observe_board",
            "args": {"profile": state["profile_id"]},
            "verify": {"kind": "field_equals", "field": "board_ok",
                       "value": True},
            "store_as": "observe",
            "detail": "observed the board"}


def _decide_2048(state, providers):
    """The decide glue for the 2048 profile (plan §4g step 2 —
    NOT a tool call): read the observed grid, return the act
    step (one browser_press arrow key), None when the board is
    already won/lost, or {"halt": reason}. No move that changes
    nothing is ever built: ``two048_best_move`` returns None
    exactly when no arrow key changes the board, and that is
    the game being over — the session ends "lost" with the
    board in words, a completion, not a halt-and-ask (there is
    nothing to ask: no 50/50 exists in 2048, every legal move
    is safe). No point, no fence, no cursor: a key press has
    no screen point to aim at — the pre-turn focus check is
    what keeps the key out of the wrong window."""
    profile = GAME_PROFILES[state["profile_id"]]
    observe = state.get("observe") or {}
    board = observe.get("board")
    state["_turn_observe"] = observe
    if not board:
        entry = {"ms": 0.0, "status": "error", "verified": False,
                 "detail": "the board was not read, so no move "
                           "could be decided"}
        state["_decide_log"].append(entry)
        return {"halt": "the board was not read — I stopped "
                        "rather than move blind."}
    win_tile = int((profile.get("end_detection") or {}).get(
        "win_tile", 2048))
    status = two048_board_status(board, win_tile=win_tile)
    if status in ("won", "lost"):
        state["_end_status"] = status
        entry = {"ms": 0.0, "status": "success", "verified": True,
                 "detail": f"the board is already {status}"}
        state["_decide_log"].append(entry)
        return None
    started = providers["clock"]()
    move = two048_best_move(board)
    decide_ms = round((providers["clock"]() - started) * 1000.0, 1)
    state["_decide_ms"] = decide_ms
    if move is None:
        # No arrow key changes the board: the game is over, and
        # it is a loss — end the session, do not halt-and-ask.
        state["_end_status"] = "lost"
        state["_decide_log"].append(
            {"ms": decide_ms, "status": "success", "verified": True,
             "detail": "no arrow key changes the board — the game "
                       "is over"})
        return None
    direction = move["direction"]
    key = move["key"]
    state["last_move"] = {
        "action": "move", "direction": direction, "key": key,
        "predicted": {"from": board, "to": "merged + one new tile"},
        "reason": str(move.get("reason") or ""),
    }
    detail = (f"best move: press {key} ({move.get('reason') or ''})")
    state["_decide_log"].append(
        {"ms": decide_ms, "status": "success", "verified": True,
         "detail": detail})
    return {"tool": "browser_press", "args": {"key": key},
            "verify": {"kind": "ok"},
            "store_as": "act",
            "detail": (f"pressed {key}; board merges "
                       f"{move.get('merged', 0)} and one new tile "
                       "spawns")}


def _solitaire_point_for(state, location, board):
    """The screen point for a board location, from the last
    observe's ``card_points`` — or None when the read gave no
    point for it. ``location`` is a move from/to tuple:
    ("tableau", pile, index) names the card itself,
    ("tableau", pile) names the pile's top card (or its empty
    slot), ("foundation", suit) the foundation pile, ("waste",)
    the waste top. A missing point is a refusal, never a
    guess: the chain does not drag toward a point it was never
    told."""
    points = state.get("card_points") or {}
    if not isinstance(location, (list, tuple)) or not location:
        return None
    if location[0] == "tableau" and len(location) == 3:
        return points.get(f"tableau:{location[1]}:{location[2]}")
    if location[0] == "tableau" and len(location) == 2:
        pile = (board.get("tableau") or [])[location[1]] \
            if location[1] < len(board.get("tableau") or []) else []
        if pile:
            return points.get(f"tableau:{location[1]}:top")
        return points.get(f"tableau:{location[1]}:empty")
    if location[0] == "foundation":
        return points.get(f"foundation:{location[1]}")
    if location[0] == "waste":
        return points.get("waste")
    if location[0] == "stock":
        return points.get("stock")
    return None


def _build_solitaire_drag_step(state, providers, move):
    """The act step for a Solitaire drag (plan §4g step 3 —
    NOT a tool call itself): validate the move against the
    Klondike rules a second time, resolve both endpoints to
    screen points, fence both inside the board rect, and
    return the ``drag_mouse`` step — or {"halt": reason} when
    any of those refuses. The refusal happens BEFORE any tool
    call: an illegal drag is never sent, a drag with no screen
    point is never aimed blind, and a drag whose endpoint
    falls outside the board rect is never dispatched. The
    drag_mouse tool itself is the existing SendInput drag
    (press -> move -> release); the chain's verify step is
    what proves it landed."""
    board = (state.get("observe") or {}).get("board")
    if solitaire_apply_move(board, move) is None:
        state["_decide_log"].append(
            {"ms": state.get("_decide_ms") or 0.0, "status": "error",
             "verified": False,
             "detail": "the decided drag is not legal under the "
                       "Klondike rules"})
        return {"halt": (
            "the drag I decided is not legal under the Klondike "
            "rules — I refused it before acting rather than drag "
            "a card where it cannot go.")}
    start = _solitaire_point_for(state, move["from"], board)
    end = _solitaire_point_for(state, move["to"], board)
    if start is None or end is None:
        state["_decide_log"].append(
            {"ms": state.get("_decide_ms") or 0.0, "status": "error",
             "verified": False,
             "detail": "a drag endpoint has no screen point"})
        return {"halt": (
            "the drag has no screen point for one of its ends — "
            "the board read gave no point for it, so I stopped "
            "rather than drag blind.")}
    for point in (start, end):
        inside, fence_detail = providers["fence"](
            point[0], point[1], state["board_rect"])
        if not inside:
            reason = ""
            if isinstance(fence_detail, dict):
                reason = str(fence_detail.get("reason") or "")
            state["_decide_log"].append(
                {"ms": state.get("_decide_ms") or 0.0,
                 "status": "error", "verified": False,
                 "detail": f"drag endpoint {point} is outside the "
                           "board rect"})
            return {"halt": (
                f"the drag endpoint {point} is outside the board "
                f"rect — refused before any drag ({reason}).")}
    state["last_move"] = {
        "action": "drag", "from": list(move["from"]),
        "to": list(move["to"]), "cards": list(move.get("cards") or []),
        "point": [int(start[0]), int(start[1])],
        "to_point": [int(end[0]), int(end[1])],
        "predicted": {"from": move["from"], "to": move["to"]},
        "reason": str(move.get("reason") or ""),
    }
    # The cursor ends at the DROP point after a drag, not the
    # start — the pre-turn takeover check compares against this,
    # so recording the start would halt the next turn as a
    # false "you moved the mouse".
    state["last_cursor"] = (int(end[0]), int(end[1]))
    detail = (f"drag {', '.join(move.get('cards') or [])} from "
              f"({start[0]}, {start[1]}) to ({end[0]}, {end[1]}) "
              f"({move.get('reason') or 'legal drag'})")
    state["_decide_log"].append(
        {"ms": state.get("_decide_ms") or 0.0, "status": "success",
         "verified": True, "detail": detail})
    return {"tool": "drag_mouse",
            "args": {"x1": int(start[0]), "y1": int(start[1]),
                     "x2": int(end[0]), "y2": int(end[1])},
            "verify": {"kind": "ok"},
            "store_as": "act",
            "detail": detail + "; verify by re-reading the board"}


def _decide_solitaire(state, providers):
    """The decide glue for the Solitaire profile (plan §4g step
    2 — NOT a tool call): read the observed board, return the
    act step (one drag_mouse drag, or one click_anywhere stock
    click), None when the board is already won/lost, or
    {"halt": reason}. The strategy is the profile's honest
    one (§5b Proof 5): foundation drags first (lowest rank
    first), then tableau drags that uncover a face-down card,
    then waste-to-tableau drags, then plain tableau drags,
    then a stock draw, then a redeal — no engine, no lookahead.
    No move ever depends on a hidden card: the solver only
    reads face-up cards, and a move that would need to know
    one is never built. No legal move at all is the game being
    over — the session ends "lost", a completion, not a
    halt-and-ask. A board whose only moves are repeats of
    drags already played halts and asks instead of looping."""
    profile = GAME_PROFILES[state["profile_id"]]
    observe = state.get("observe") or {}
    board = observe.get("board")
    state["_turn_observe"] = observe
    if not board:
        entry = {"ms": 0.0, "status": "error", "verified": False,
                 "detail": "the board was not read, so no move "
                           "could be decided"}
        state["_decide_log"].append(entry)
        return {"halt": "the board was not read — I stopped "
                        "rather than move blind."}
    status = solitaire_board_status(board)
    if status in ("won", "lost"):
        state["_end_status"] = status
        entry = {"ms": 0.0, "status": "success", "verified": True,
                 "detail": f"the board is already {status}"}
        state["_decide_log"].append(entry)
        return None
    started = providers["clock"]()
    played = [(move.get("from"), move.get("to"))
              for move in (state.get("moves") or [])
              if move.get("action") == "drag"]
    move = solitaire_best_move(board, played_drags=played)
    decide_ms = round((providers["clock"]() - started) * 1000.0, 1)
    state["_decide_ms"] = decide_ms
    if move is None:
        state["_decide_log"].append(
            {"ms": decide_ms, "status": "error", "verified": False,
             "detail": "no legal move — the only moves left are "
                       "drags already played this session"})
        return {"halt": (
            "there is no new legal move — the only drags left are "
            "ones I already tried this session, and repeating them "
            "would just loop. Pick a move, or say stop.")}
    if move["kind"] in ("draw", "redeal"):
        # One redeal per cycle: after a redeal, the stock holds
        # the same cards in the same order, so a second redeal
        # with no drag in between can never find a new move —
        # it would loop draw -> redeal -> draw until the move
        # cap. A second redeal is therefore the game being
        # over, not a move: the session ends "lost".
        if move["kind"] == "redeal" and state.get("_redeal_used"):
            state["_end_status"] = "lost"
            state["_decide_log"].append(
                {"ms": decide_ms, "status": "success",
                 "verified": True,
                 "detail": "the waste has already been turned over "
                           "once since the last drag and no playable "
                           "card appeared — the game is over"})
            return None
        point = _solitaire_point_for(state, ("stock",), board)
        if point is None:
            state["_decide_log"].append(
                {"ms": decide_ms, "status": "error",
                 "verified": False,
                 "detail": "the stock has no screen point"})
            return {"halt": (
                "the stock has no screen point — I stopped rather "
                "than click blind.")}
        inside, fence_detail = providers["fence"](
            point[0], point[1], state["board_rect"])
        if not inside:
            reason = ""
            if isinstance(fence_detail, dict):
                reason = str(fence_detail.get("reason") or "")
            state["_decide_log"].append(
                {"ms": decide_ms, "status": "error",
                 "verified": False,
                 "detail": f"stock point {point} is outside the "
                           "board rect"})
            return {"halt": (
                f"the stock point {point} is outside the board "
                f"rect — refused before any click ({reason}).")}
        state["last_move"] = {
            "action": move["kind"], "point": [int(point[0]),
                                              int(point[1])],
            "predicted": {"stock": board.get("stock"),
                          "waste": len(board.get("waste") or [])},
            "reason": str(move.get("reason") or ""),
        }
        state["last_cursor"] = (int(point[0]), int(point[1]))
        detail = (f"{move['kind']} the stock "
                  f"({move.get('reason') or ''})")
        state["_decide_log"].append(
            {"ms": decide_ms, "status": "success", "verified": True,
             "detail": detail})
        return {"tool": "click_anywhere",
                "args": {"action": "click",
                         "target": f"{point[0]},{point[1]}",
                         "by": "point", "confirm": True},
                "verify": {"kind": "ok"},
                "store_as": "act",
                "detail": detail + "; verify by re-reading the board"}
    return _build_solitaire_drag_step(state, providers, move)


def _decide(state, providers):
    """The decide glue (plan §4g step 2 — NOT a tool call):
    read the observed board, return the act step, None when the
    board is already won/lost, or {"halt": reason} when no
    provably-safe move exists. Records the decide outcome in
    the state's decide log for the transcript."""
    if state.get("profile_id") == "2048-browser":
        return _decide_2048(state, providers)
    if state.get("profile_id") == "solitaire-klondike":
        return _decide_solitaire(state, providers)
    profile = GAME_PROFILES[state["profile_id"]]
    observe = state.get("observe") or {}
    board = observe.get("board")
    state["_turn_observe"] = observe
    if not board:
        entry = {"ms": 0.0, "status": "error", "verified": False,
                 "detail": "the board was not read, so no move "
                           "could be decided"}
        state["_decide_log"].append(entry)
        return {"halt": "the board was not read — I stopped "
                        "rather than move blind."}
    mine_count = (profile.get("end_detection") or {}).get("mine_count")
    status = minesweeper_board_status(board, mine_count=mine_count)
    if status in ("won", "lost"):
        state["_end_status"] = status
        entry = {"ms": 0.0, "status": "success", "verified": True,
                 "detail": f"the board is already {status}"}
        state["_decide_log"].append(entry)
        return None
    started = providers["clock"]()
    solver = profile.get("solver") or {}
    move = minesweeper_safe_move(
        board, mine_count=mine_count,
        frontier_limit=int(solver.get("frontier_limit", 20)),
        timeout_ms=int(solver.get("timeout_ms", 100)))
    decide_ms = round((providers["clock"]() - started) * 1000.0, 1)
    state["_decide_ms"] = decide_ms
    if move is None:
        ambiguous = minesweeper_ambiguous_cells(board)
        if ambiguous:
            shown = ambiguous[:4]
            cells = " or ".join(
                f"row {r + 1}, column {c + 1}" for r, c in shown)
            extra = (f" (and {len(ambiguous) - len(shown)} more)"
                     if len(ambiguous) > len(shown) else "")
            detail = (f"no provably-safe move — I can't tell "
                      f"whether {cells}{extra} is the mine")
        else:
            detail = ("no provably-safe move — the board may have "
                      "been misread")
        state["_decide_log"].append(
            {"ms": decide_ms, "status": "error", "verified": False,
             "detail": detail})
        return {"halt": (
            f"{detail[0].upper() + detail[1:]} — pick one, or say "
            "stop. I never guess a 50/50 cell.")}
    row, col = int(move["row"]), int(move["col"])
    point = _cell_screen_point(state, row, col)
    if point is None:
        state["_decide_log"].append(
            {"ms": decide_ms, "status": "error", "verified": False,
             "detail": f"cell (row {row + 1}, column {col + 1}) has "
                       "no screen point"})
        return {"halt": (
            f"cell (row {row + 1}, column {col + 1}) has no screen "
            "point — the calibration is stale, so I stopped.")}
    inside, fence_detail = providers["fence"](
        point[0], point[1], state["board_rect"])
    if not inside:
        reason = ""
        if isinstance(fence_detail, dict):
            reason = str(fence_detail.get("reason") or "")
        state["_decide_log"].append(
            {"ms": decide_ms, "status": "error", "verified": False,
             "detail": f"cell (row {row + 1}, column {col + 1}) "
                       f"point {point} is outside the board rect"})
        return {"halt": (
            f"the cell (row {row + 1}, column {col + 1}) point "
            f"{point} is outside the board rect — refused before "
            f"any click ({reason}).")}
    action = move["action"]
    tool = (profile.get("moves") or {}).get(action, {}).get("tool")
    if action == "flag":
        tool = tool or "mouse_control"
        args = {"action": "right_click", "x": point[0], "y": point[1]}
        verb = "right-clicked"
    else:
        tool = tool or "click_anywhere"
        args = {"action": "click", "target": f"{point[0]},{point[1]}",
                "by": "point", "confirm": True}
        verb = "clicked"
    predicted_to = ("flagged" if action == "flag" else "revealed")
    state["last_move"] = {
        "action": action, "row": row, "col": col, "point": point,
        "predicted": {"from": board[row][col], "to": predicted_to},
        "reason": str(move.get("reason") or ""),
    }
    state["last_cursor"] = point
    detail = (f"safe move: {action} row {row + 1}, column {col + 1} "
              f"({move.get('reason') or 'proven safe'})")
    state["_decide_log"].append(
        {"ms": decide_ms, "status": "success", "verified": True,
         "detail": detail})
    return {"tool": tool, "args": args, "verify": {"kind": "ok"},
            "store_as": "act",
            "detail": (f"{verb} ({point[0]}, {point[1]}); cell "
                       f"(row {row + 1}, column {col + 1}) "
                       f"{board[row][col]} -> {predicted_to}")}


def _verify_2048_move(state, before, after):
    """(ok, reason): did the board change EXACTLY as the last
    arrow key predicted — the merge rule applied, plus exactly
    one new tile? Pure logic, no tool call.

    A successful 2048 move does two things: the merge rule
    slides and merges the board (computed from the before
    board by ``two048_apply_move``), and the game spawns
    exactly one new tile — a 2 or a 4 — in a cell that was
    empty in the merged board. That is the predicted change,
    the same closure shape as the Minesweeper flood (§12,
    entry 5): the move's effect under the game's rule, not one
    cell. A board identical to before means the game ignored
    the key (a no-change move is caught here, never claimed);
    a spawn of any other value, a spawn in an occupied cell,
    two spawns, or any other change is not the predicted
    change. The score is a secondary signal only (like
    Minesweeper's mine counter): it never overrides the board
    parse."""
    move = state.get("last_move") or {}
    direction = move.get("direction")
    if direction not in ("up", "left", "down", "right"):
        return False, "no outstanding move to verify against"
    if _board_hash(before) == _board_hash(after):
        return False, (
            "the board did not change after the key press — the "
            "game did not respond to it (the page ignored the key, "
            "or the key went to another tab)")
    try:
        merged, _merged_value, changed = two048_apply_move(
            before, direction)
        if not changed:
            return False, (
                "the arrow key did not change the board — the move "
                "I sent was a no-change move, so it is unverified")
        spawns = []
        for row in range(4):
            for col in range(4):
                if after[row][col] == merged[row][col]:
                    continue
                if merged[row][col] != 0:
                    return False, (
                        "the board changed in a way I didn't predict "
                        f"— cell (row {row + 1}, column {col + 1}) "
                        f"changed from {merged[row][col]} to "
                        f"{after[row][col]}, which is not the merge "
                        "rule")
                if after[row][col] not in (2, 4):
                    return False, (
                        "the board changed in a way I didn't predict "
                        f"— the new tile is {after[row][col]}, not "
                        "a 2 or a 4")
                spawns.append((row, col))
    except (IndexError, TypeError):
        return False, "the board changed shape mid-move"
    if len(spawns) != 1:
        return False, (
            f"the board gained {len(spawns)} new tiles instead of "
            "exactly one — the move is unverified")
    return True, ""


def _verify_solitaire_move(state, before, after):
    """(ok, reason): did the board change EXACTLY as the last
    drag predicted — the dragged card(s) are where the drag
    predicted and nothing else changed? Pure logic, no tool
    call. The prediction is ``solitaire_apply_move`` on the
    before board: the moved cards land on the target pile, the
    source pile loses them, and a newly exposed face-down card
    flips face-up — its identity is a wildcard (it arrives
    with the re-observe, never from the prediction), so the
    comparison is ``solitaire_boards_match``, not equality.
    A card anywhere else, a wrong landing, or a flip that did
    not happen is not the predicted change."""
    move = state.get("last_move") or {}
    if move.get("action") != "drag":
        return False, "no outstanding drag to verify against"
    drag = {"kind": "drag",
            "from": tuple(move.get("from") or ()),
            "to": tuple(move.get("to") or ())}
    try:
        predicted = solitaire_apply_move(before, drag)
    except (IndexError, TypeError):
        return False, "the board changed shape mid-drag"
    if predicted is None:
        return False, (
            "the drag I sent is not legal under the Klondike "
            "rules — it should never have been built")
    if not solitaire_boards_match(predicted, after):
        return False, (
            "the board changed in a way I didn't predict after "
            "the drag — the card is not where the drag should "
            "have put it, or something else changed too")
    return True, ""


def _verify_solitaire_draw(state, before, after):
    """(ok, reason): did a stock draw / redeal change the board
    EXACTLY as predicted? Pure logic, no tool call. The drawn
    card's identity is hidden in the stock, so no prediction
    can name it: a draw must show stock - 1, waste + 1 with a
    face-up card on top, and the tableau and foundations
    identical. A redeal must show the waste turned over into
    the stock (stock = the old waste count, waste empty) and
    everything else identical. Anything else is not the
    predicted change."""
    move = state.get("last_move") or {}
    action = move.get("action")
    if action not in ("draw", "redeal"):
        return False, "no outstanding stock move to verify against"
    try:
        if action == "draw":
            if after.get("stock") != before.get("stock") - 1:
                return False, (
                    "the stock did not shrink by one after the "
                    "draw — the click did not draw a card")
            if len(after.get("waste") or []) != \
                    len(before.get("waste") or []) + 1:
                return False, (
                    "the waste did not gain exactly one card after "
                    "the draw")
            if not (after.get("waste") or [])[-1].get("face_up"):
                return False, (
                    "the drawn card is not face-up — the draw did "
                    "not land as predicted")
            if (after.get("waste") or [])[:-1] != before.get("waste"):
                return False, (
                    "the waste changed in a way I didn't predict "
                    "after the draw")
        else:
            if after.get("stock") != len(before.get("waste") or []):
                return False, (
                    "the redeal did not turn the waste over into "
                    "the stock")
            if after.get("waste"):
                return False, (
                    "the waste is not empty after the redeal")
        if after.get("tableau") != before.get("tableau"):
            return False, (
                "the tableau changed after a stock move — the move "
                "is unverified")
        if after.get("foundations") != before.get("foundations"):
            return False, (
                "a foundation changed after a stock move — the move "
                "is unverified")
    except (IndexError, TypeError, AttributeError):
        return False, "the board changed shape mid-move"
    return True, ""


def _compare(state, providers):
    """The verify compare (plan §4g step 4 — builder glue, not
    a tool call): did the board change EXACTLY as predicted?
    Returns None (verified — the turn is done), "retry" (the
    board did not change at all, and the act has not been
    retried yet — the builder re-observes and re-aims once),
    or {"halt": reason}."""
    before = (state.get("observe") or {}).get("board")
    after = (state.get("verify") or {}).get("board")
    if before is None or after is None:
        return {"halt": "the verify read came back without a "
                        "board — the move is unverified, so I stopped."}
    if state.get("profile_id") == "solitaire-klondike":
        # The drag rule (§2d, §5b Proof 5): a drag whose verify
        # shows the card did NOT move halts and reports — NEVER
        # a second blind drag. No retry, no re-aim: the board
        # is unchanged, so the drag was dropped, and dragging
        # again without knowing why would be guessing with the
        # user's cards.
        if _board_hash(before) == _board_hash(after):
            act_word = ("drag" if (state.get("last_move") or {}).get(
                "action") == "drag" else "stock click")
            return {"halt": (
                f"the {act_word} did not move the card — the board "
                "did not change after it, so the move is unverified "
                "and I stopped rather than drag again blind.")}
    if _board_hash(before) == _board_hash(after):
        if state.get("act_retries", 0) == 0:
            state["act_retries"] = 1
            return "retry"
        act_word = ("key press" if state.get("profile_id")
                    == "2048-browser" else "click")
        return {"halt": (
            f"the board did not change after the {act_word} — the "
            "game did not respond to it, even on a second try.")}
    if state.get("profile_id") == "2048-browser":
        ok, reason = _verify_2048_move(state, before, after)
    elif state.get("profile_id") == "solitaire-klondike":
        if (state.get("last_move") or {}).get("action") == "drag":
            ok, reason = _verify_solitaire_move(state, before, after)
        else:
            ok, reason = _verify_solitaire_draw(state, before, after)
    else:
        ok, reason = _verify_move_predicted(state, before, after)
    if not ok:
        return {"halt": reason}
    state["_move_verified"] = True
    move = state.get("last_move") or {}
    if state.get("profile_id") == "solitaire-klondike":
        # A verified drag resets the redeal guard (a card moved,
        # so a fresh cycle can find something new); a verified
        # redeal sets it (one redeal per cycle — see
        # _decide_solitaire). A draw leaves it alone.
        if move.get("action") == "drag":
            state["_redeal_used"] = False
        elif move.get("action") == "redeal":
            state["_redeal_used"] = True
    if state.get("profile_id") == "2048-browser":
        state["moves"].append({
            "turn": state["turn"], "action": move.get("action"),
            "direction": move.get("direction"),
            "key": move.get("key"),
            "predicted": move.get("predicted"),
            "verified": True,
        })
    elif state.get("profile_id") == "solitaire-klondike":
        state["moves"].append({
            "turn": state["turn"], "action": move.get("action"),
            "from": move.get("from"), "to": move.get("to"),
            "cards": move.get("cards"),
            "predicted": move.get("predicted"),
            "verified": True,
        })
    else:
        state["moves"].append({
            "turn": state["turn"], "action": move.get("action"),
            "row": move.get("row"), "col": move.get("col"),
            "point": list(move.get("point") or []),
            "predicted": move.get("predicted"),
            "verified": True,
        })
    profile = GAME_PROFILES[state["profile_id"]]
    if state.get("profile_id") == "2048-browser":
        win_tile = int((profile.get("end_detection") or {}).get(
            "win_tile", 2048))
        status = two048_board_status(after, win_tile=win_tile)
    elif state.get("profile_id") == "solitaire-klondike":
        status = solitaire_board_status(after)
    else:
        mine_count = (profile.get("end_detection") or {}).get(
            "mine_count")
        status = minesweeper_board_status(after, mine_count=mine_count)
    if status in ("won", "lost"):
        state["_end_status"] = status
    return None


def _make_turn_builder(state, providers):
    """The turn's step builder for live_chain(): observe ->
    decide -> act -> verify -> compare, one step at a time,
    each verified before the next is built."""
    def builder(_state):
        phase = state.get("_phase", "observe")
        if phase == "observe":
            state["_phase"] = "decide"
            return _observe_step(state)
        if phase == "decide":
            step = _decide(state, providers)
            if step is None or "halt" in step:
                return step
            state["_phase"] = "verify"
            return step
        if phase == "verify":
            state["_phase"] = "compare"
            # Drag settle (Solitaire profile): a card drag has
            # an animation — the card flies, the uncovered card
            # flips — and re-observing mid-flight would read a
            # board that has not landed yet. The profile names
            # its settle in ms; the wait happens here, before
            # the verify read is built, and lands inside the
            # move's total time (the per-stage verify_ms is the
            # read itself). Profiles without a settle wait zero.
            profile = GAME_PROFILES[state["profile_id"]]
            settle_ms = profile.get("settle_ms") or 0
            if settle_ms:
                time.sleep(float(settle_ms) / 1000.0)
            return {"read": "observe_board",
                    "args": {"profile": state["profile_id"]},
                    "verify": {"kind": "field_equals",
                               "field": "board_ok", "value": True},
                    "store_as": "verify",
                    "detail": "re-read the board to verify the move"}
        # phase == "compare": the verify read has landed; judge it.
        outcome = _compare(state, providers)
        if outcome == "retry":
            state["_phase"] = "decide"
            return _observe_step(state)
        return outcome

    return builder


def _stamp_turn_results(state, result):
    """Append one live_chain() result's per-step evidence to the
    transcript (plan §4g reporting: attempted vs verified, with
    per-step ms), inserting each decide entry after the observe
    it followed. The transcript is the session ledger's body
    and the source of every status line — nothing is reported
    from memory or from a funnel "success" string."""
    turn = state["turn"]
    decides = list(state.get("_decide_log") or [])
    state["_decide_log"] = []
    decide_index = 0
    stamped = []
    for entry in result.step_results:
        stamped.append({
            "turn": turn, "step": entry.get("step"),
            "kind": entry.get("kind"), "name": entry.get("name"),
            "status": ("success" if entry.get("verified")
                       else "error"),
            "verified": bool(entry.get("verified")),
            "ms": entry.get("ms"),
            "detail": entry.get("detail", ""),
            "reason": entry.get("reason", ""),
        })
        if (entry.get("kind") == "read"
                and entry.get("name") == "observe_board"
                and decide_index < len(decides)):
            decide = decides[decide_index]
            decide_index += 1
            next_step = (stamped[-1].get("step") or 0) + 1
            stamped.append({
                "turn": turn, "step": next_step,
                "kind": "decide", "name": "decide",
                "status": decide.get("status", "success"),
                "verified": bool(decide.get("verified", True)),
                "ms": decide.get("ms", 0.0),
                "detail": decide.get("detail", ""),
                "reason": "",
            })
    state["transcript"].extend(stamped)
    return stamped


def _run_one_turn(state, providers):
    """One turn through live_chain(): observe -> decide -> act
    -> verify. Returns the ReplayResult."""
    from .brain.teach import live_chain

    builder = _make_turn_builder(state, providers)
    reads = {"observe_board": lambda args: _read_observe(
        args, state=state, providers=providers)}
    try:
        available = providers["available_tools"]()
    except Exception:  # noqa: BLE001 — an unreadable registry
        available = None
    return live_chain(
        builder, providers["executor"], state, reads=reads,
        available_tools=available,
        stop_check=lambda: _stop_requested(state, providers),
        max_steps=12)


def _record_turn_timing(state, result, turn_started, providers):
    """Assemble the turn's per-stage timings entry (plan §4b/
    §4e) from the observe read's own capture/parse split, the
    decide timing, and live_chain's per-step ms."""
    observe = state.get("_turn_observe") or {}
    act_ms = 0.0
    verify_ms = 0.0
    for entry in result.step_results:
        if entry.get("kind") == "tool":
            act_ms = float(entry.get("ms") or 0.0)
        if (entry.get("kind") == "read"
                and entry.get("name") == "observe_board"):
            verify_ms = float(entry.get("ms") or 0.0)
    total_ms = round(
        (providers["clock"]() - turn_started) * 1000.0, 1)
    state["timings"].append({
        "move": state["moves_played"] + 1,
        "capture_ms": float(observe.get("capture_ms") or 0.0),
        "parse_ms": float(observe.get("parse_ms") or 0.0),
        "decide_ms": float(state.get("_decide_ms") or 0.0),
        "act_ms": act_ms,
        "verify_ms": verify_ms,
        "total_ms": total_ms,
    })


def _describe_board(profile, board) -> str:
    """The board in words, dispatched by profile: Minesweeper
    counts cells and flags; 2048 counts tiles and the largest
    tile. The summary, status, and stop lines never know which
    game ran."""
    if (profile or {}).get("id") == "2048-browser":
        return two048_describe_board(board)
    if (profile or {}).get("id") == "solitaire-klondike":
        return solitaire_describe_board(board)
    return minesweeper_describe_board(board, mine_count=(
        ((profile or {}).get("end_detection") or {}).get("mine_count")))


def _session_summary(state) -> str:
    """The session in words, from the transcript — never
    invented: game, outcome, verified moves, board in words,
    halt reason when there is one."""
    profile = GAME_PROFILES[state["profile_id"]]
    display = profile.get("display_name") or state["profile_id"]
    outcome = state.get("outcome") or "unfinished"
    elapsed = 0.0
    try:
        elapsed = (time.monotonic()
                   - state["started_at_monotonic"]) / 60.0
    except Exception:  # noqa: BLE001 — a broken clock still reports
        pass
    board = state.get("board") or (state.get("observe") or {}).get(
        "board") or []
    words = _describe_board(profile, board)
    summary = (f"{display} — {outcome}: "
               f"{state['moves_played']} verified move(s) in "
               f"{elapsed:.1f} minute(s). {words}")
    if state.get("halt_reason"):
        summary += f" Stopped because: {state['halt_reason']}"
    return summary


def _end_session(state, outcome, reason, report):
    """Close a session: record the outcome, write the ledger,
    remember the summary for later status queries, clear the
    running session, and report the final line."""
    state["outcome"] = outcome
    if outcome == "halted":
        state["halt_reason"] = reason
    elif reason:
        state["halt_reason"] = reason
    state["ended_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    state["last_move"] = None
    summary = _session_summary(state)
    _write_session_ledger(state)
    with _SESSION_LOCK:
        _SESSION["last_summary"] = summary
        if _SESSION.get("state") is state:
            _SESSION["state"] = None
    if report is not None:
        try:
            report(summary)
        except Exception:  # noqa: BLE001 — reporting never breaks
            pass
    return summary


def _run_session(state, providers, report):
    """The worker-thread turn loop: pre-turn gate, one turn
    through live_chain(), verified-move accounting, caps and
    win/lose ends. Exactly one outstanding move, always: the
    next turn's observe never runs until the current turn's
    verify has passed."""
    from .brain.teach import live_chain  # noqa: F401 — the runner
    # is live_chain; the import documents the dependency.

    profile = GAME_PROFILES[state["profile_id"]]
    try:
        while True:
            gate_kind, gate_reason = _pre_turn_gate(
                state, providers, profile)
            if gate_kind is not None:
                _end_session(state,
                             "halted" if gate_kind == "halt" else "ended",
                             gate_reason, report)
                return
            turn_started = providers["clock"]()
            state["turn"] += 1
            state["_phase"] = "observe"
            state["_move_verified"] = False
            state["_end_status"] = None
            state["act_retries"] = 0
            result = _run_one_turn(state, providers)
            _stamp_turn_results(state, result)
            if result.status == "halted":
                # The act step itself failed verification: retry
                # the turn ONCE with a re-aimed click (a fresh
                # grab re-calibrates the cell centre); a second
                # failure halts.
                last = (result.step_results[-1]
                        if result.step_results else {})
                # A failed act step is retried once — EXCEPT for
                # Solitaire: a drag is attempted once, period
                # (plan §5b Proof 5). A drag dispatch that failed
                # is a halt with the reason, not a second drag
                # built from a re-observe the chain has not
                # verified — the dropped-drag halt in _compare is
                # the same rule at the verify layer.
                if (last.get("kind") == "tool"
                        and not last.get("verified")
                        and state.get("act_retries", 0) == 0
                        and state.get("profile_id")
                        != "solitaire-klondike"):
                    state["act_retries"] = 1
                    state["_phase"] = "observe"
                    result = _run_one_turn(state, providers)
                    _stamp_turn_results(state, result)
                if result.status == "halted":
                    _end_session(state, "halted", result.reason, report)
                    return
            if result.status == "refused":
                _end_session(state, "halted", result.reason, report)
                return
            # Completed: a verified move, or a board that was
            # already won/lost at the decide.
            if state.get("_move_verified"):
                _record_turn_timing(state, result, turn_started,
                                    providers)
                state["moves_played"] += 1
                state["board"] = (state.get("verify") or {}).get(
                    "board") or state.get("board")
                state["board_hash"] = (state.get("verify") or {}).get(
                    "board_hash") or state.get("board_hash")
                state["last_move"] = None
                if state.get("_end_status"):
                    _end_session(state, state["_end_status"], "", report)
                    return
                if state["moves_played"] % 10 == 0 and report is not None:
                    try:
                        report(_session_summary(state))
                    except Exception:  # noqa: BLE001 — reporting
                        pass
            elif state.get("_end_status"):
                _end_session(state, state["_end_status"], "", report)
                return
            else:
                _end_session(state, "halted",
                             "the turn ended without a verified move",
                             report)
                return
    except Exception as exc:  # noqa: BLE001 — a driver failure
        # is a halt with the reason, never a silent thread death.
        try:
            _end_session(state, "halted",
                         f"the session driver failed ({exc})", report)
        except Exception:  # noqa: BLE001 — the ledger write
            # itself failed; the session is still over.
            with _SESSION_LOCK:
                if _SESSION.get("state") is state:
                    _SESSION["state"] = None


def _session_dir() -> Path:
    """Where session ledgers live (DATA_DIR/game_sessions/)."""
    from .config import DATA_DIR

    return DATA_DIR / "game_sessions"


def _write_session_ledger(state) -> bool:
    """Write the session ledger JSON (game, moves as cell
    coordinates, outcomes, per-stage timings, halt reason,
    per-step transcript — no pixels, no screenshots, no
    frames). Atomic write; deletable with the same wipe path
    as other VYUK data. False when the write failed."""
    ledger = {
        "session_id": state.get("session_id"),
        "profile_id": state.get("profile_id"),
        "started_at": state.get("started_at"),
        "ended_at": state.get("ended_at"),
        "outcome": state.get("outcome"),
        "moves_played": state.get("moves_played"),
        "moves": state.get("moves") or [],
        "timings": state.get("timings") or [],
        "halt_reason": state.get("halt_reason"),
        "transcript": state.get("transcript") or [],
    }
    try:
        directory = _session_dir()
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{state.get('session_id')}.json"
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(ledger, indent=2,
                                  ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception:  # noqa: BLE001 — a failed ledger write is
        return False  # disclosed by the caller, never fatal


def game_session_active() -> bool:
    """True while a game session is running."""
    with _SESSION_LOCK:
        return _SESSION.get("state") is not None


def _probe_point(state, profile):
    """The pre-flight probe point: the board-corner cell centre
    for a grid profile, the first tableau card's point for
    Solitaire (a card game has no cells — its probe aims at a
    card). None when the session has no point to aim at."""
    if profile.get("id") == "solitaire-klondike":
        points = state.get("card_points") or {}
        if "tableau:0:0" in points:
            return points["tableau:0:0"]
        for key in sorted(points):
            if key.startswith("tableau:"):
                return points[key]
        return None
    return _cell_screen_point(state, 0, 0)


def start_game_session(profile_id="minesweeper-classic", *,
                       providers=None, report=None) -> str:
    """Start a game session on a worker thread. Confirm-gated
    by the caller (the GUI confirm dialog on the typed path,
    the funnel confirm on the tool path) — this function never
    asks itself. Returns the started line, or the plain-words
    refusal when the session cannot start. Never raises."""
    with _SESSION_LOCK:
        running = _SESSION.get("state")
    if running is not None:
        profile = GAME_PROFILES.get(running.get("profile_id") or "")
        display = (profile or {}).get("display_name") or "a game"
        return (f"A game session is already running ({display}, "
                f"{running.get('moves_played', 0)} move(s) played). "
                "Stop it first — one session at a time.")
    profile, error = _get_profile(profile_id)
    if profile is None:
        return error
    providers = _providers_with(providers)
    try:
        found = providers["find_window"](profile)
    except Exception as exc:  # noqa: BLE001 — window lookup failed
        return (f"I can't start the game — finding the game window "
                f"failed ({exc}).")
    if not isinstance(found, dict) or not found.get("ok"):
        reason = ""
        if isinstance(found, dict):
            reason = str(found.get("reason") or "")
        return f"I can't start the game — {reason}"
    # UIPI pre-flight (plan §2c/§4g, session start only): the
    # pid comes from the window itself; the process-name lookup
    # is the fallback when the handle cannot yield one. A game
    # whose level cannot be read fails closed — the session
    # refuses to start blind rather than spend moves the game
    # will silently ignore. This applies ONLY to SendInput
    # channels: browser_press is CDP/extension key dispatch,
    # not OS input injection, so Windows integrity levels
    # cannot block it — a 2048 session skips this check
    # entirely (its input_channel names no SendInput).
    if "sendinput" in (profile.get("input_channel") or "").lower():
        pid = found.get("pid")
        if pid is None:
            try:
                pid = providers["find_pid"](
                    profile.get("process_names") or ())
            except Exception:  # noqa: BLE001 — lookup failed
                pid = None
        if pid is None:
            return ("I can't start the game — I couldn't find the "
                    "game's process, so I can't check whether Windows "
                    "would block my clicks. Make sure the game is open "
                    "and try again.")
        try:
            diag = providers["integrity"](pid)
        except Exception as exc:  # noqa: BLE001 — the check itself
            return (f"I can't start the game — the input check "
                    f"failed ({exc}).")
        if isinstance(diag, dict) and diag.get("blocked"):
            return ("I can't start the game — "
                    + str(diag.get("reason")
                          or "Windows would block my clicks."))
    session_id = "%s-%s-%04d" % (
        profile["id"], time.strftime("%Y%m%d-%H%M%S"),
        random.randint(0, 9999))
    state = _new_chain_state(profile, found, session_id)
    # First read: calibrates the board and proves the reader
    # sees it. A failure here refuses the session with the
    # reason — no thread starts on an unreadable board. The
    # read is profile-dispatched (pixels for Minesweeper, the
    # DOM for 2048), never the pixel reader directly.
    first = _read_observe({}, state=state, providers=providers)
    if not first.get("ok"):
        return (f"I can't start the game — "
                f"{first.get('reason') or 'the board could not be read.'}")
    state["board"] = first["board"]
    state["board_hash"] = first["board_hash"]
    state["last_observe"] = first
    # Pre-flight input probe (plan §4g): for a mouse profile,
    # move the cursor to a board-corner cell centre and read it
    # back — no click, a probe must not spend a move. A
    # disagreeing read-back, or an unreadable cursor, refuses
    # the session with the exact reason. The first real move is
    # itself the live probe. A keyboard profile (2048) has no
    # point to aim at, so it skips the cursor probe: the first
    # DOM read above already proved the page is readable, and
    # the first real key press is the live probe.
    if "mouse" in (profile.get("input_channel") or "").lower():
        point = _probe_point(state, profile)
        if point is None:
            return ("I can't start the game — the board read gave "
                    "no point to aim the input probe at.")
        try:
            providers["move_cursor"](point[0], point[1])
            back = providers["cursor_pos"]()
        except Exception as exc:  # noqa: BLE001 — the probe itself
            return (f"I can't start the game — the input probe "
                    f"failed ({exc}).")
        if back is None:
            return ("I can't start the game — I moved the cursor to "
                    "the board but could not read it back, so I can't "
                    "prove clicks would land.")
        try:
            off = (abs(int(back[0]) - int(point[0])) > 2
                   or abs(int(back[1]) - int(point[1])) > 2)
        except (TypeError, ValueError, IndexError):
            off = True
        if off:
            return ("I can't start the game — I moved the cursor to "
                    f"{point} but it read back at {back}, so clicks "
                    "would not land where I aim them.")
        state["last_cursor"] = point
    with _SESSION_LOCK:
        _SESSION["state"] = state
    thread = threading.Thread(target=_run_session,
                              args=(state, providers, report),
                              daemon=True)
    state["thread"] = thread
    thread.start()
    caps = profile.get("caps") or {}
    extra = profile.get("start_extra") or ""
    blurb = profile.get("session_blurb") or (
        "I'll play one verified move at a time.")
    return (f"Starting {profile.get('display_name')}{extra} — up to "
            f"{caps.get('max_moves', 100)} moves, "
            f"{caps.get('max_minutes', 30)} minutes. {blurb} Say "
            "'stop playing' any time to stop.")


def stop_game_session() -> str:
    """End the running session at once. Stopping is always
    free — no confirm. Sets the stop flag; the chain halts on
    its next tick (≤ 1 tick) and reports where it stopped.
    Never raises."""
    with _SESSION_LOCK:
        state = _SESSION.get("state")
    if state is None:
        return "No game session is running."
    state["stop_requested"] = True
    profile = GAME_PROFILES.get(state.get("profile_id") or {})
    display = (profile or {}).get("display_name") or "the game"
    board = state.get("board") or []
    words = _describe_board(profile, board)
    return (f"Stopping {display} after "
            f"{state.get('moves_played', 0)} verified move(s) — "
            f"{words}")


def game_session_status() -> str:
    """The session status, from the ChainState / ledger —
    never invented. Live while a session runs; the last
    session's summary after it ends."""
    with _SESSION_LOCK:
        state = _SESSION.get("state")
        last = _SESSION.get("last_summary") or ""
    if state is None:
        if last:
            return ("No game session is running right now. "
                    f"Last session: {last}")
        return "No game session is running."
    profile = GAME_PROFILES.get(state.get("profile_id") or {})
    display = (profile or {}).get("display_name") or "the game"
    try:
        elapsed = (time.monotonic()
                   - state["started_at_monotonic"]) / 60.0
    except Exception:  # noqa: BLE001 — a broken clock still reports
        elapsed = 0.0
    board = state.get("board") or []
    words = _describe_board(profile, board)
    last_move = state.get("last_move") or {}
    last_words = ""
    if last_move:
        if last_move.get("direction"):
            last_words = (f" Last move: {last_move.get('key')} "
                          f"({last_move.get('direction')}).")
        elif last_move.get("action") == "drag":
            last_words = (f" Last move: dragged "
                          f"{', '.join(last_move.get('cards') or [])}.")
        elif last_move.get("action") in ("draw", "redeal"):
            last_words = (f" Last move: {last_move.get('action')} "
                          "the stock.")
        else:
            last_words = (f" Last move: {last_move.get('action')} row "
                          f"{int(last_move.get('row', 0)) + 1}, column "
                          f"{int(last_move.get('col', 0)) + 1}.")
    timings = state.get("timings") or []
    timing_words = ""
    if timings:
        totals = sorted(t["total_ms"] for t in timings)
        median = totals[len(totals) // 2]
        timing_words = (f" {len(timings)} timed move(s), median "
                        f"{median:.0f} ms, slowest "
                        f"{totals[-1]:.0f} ms (budget 1,000 ms).")
    return (f"{display} — {state.get('moves_played', 0)} verified "
            f"move(s) in {elapsed:.1f} minute(s). {words}."
            f"{last_words}{timing_words}")


def play_game(action: str = "status",
             game: str = "minesweeper-classic") -> str:
    """The thin play_game tool handler (plan §4g): start /
    stop / status only. The work is done by the existing tools
    in the chain — this handler does NO observing, NO deciding,
    NO clicking, NO verifying. "start" is confirm-gated by the
    funnel before this runs; stopping is always free."""
    verb = (action or "").strip().lower()
    if verb == "start":
        return start_game_session(game or "minesweeper-classic")
    if verb == "stop":
        return stop_game_session()
    if verb == "status":
        return game_session_status()
    return _unknown_action(verb, "start, stop, status")


# ---------------------------------------------------------------------------
# Phase 12 reflex entry (Wave 3 load-bearing fix-up, 2026-12-05).
#
# ReflexEngine / ReflexSession (core/desktop/reflex_loop.py) had zero
# production callers — "Play Dino" could not start. This section is
# the voice entry: reflex_game (start / stop / status).
#
# Start, in order: (1) a slow observe grabs one full-screen frame
# and derives the ROI + trigger strip from the pixels actually on
# screen — the Dino ground line + dino blob, or the clicker target
# blob; (2) if the game is not visible, Dino is opened through the
# existing slow tier (launch_application chrome chrome://dino) and
# the observe runs again — the clicker has no shippable page, so
# it refuses honestly when its page is not already open; (3) the
# rule set is compiled from the observed geometry with the
# factories in reflex_loop.py (dino_rule_set / clicker_rule_set) —
# no per-game module; (4) ReflexSession.start() runs the capture
# guard + input pre-flight + capture warm-up; (5) Space is pressed
# once to start the Dino game itself (the game sits paused until
# the first Space — the loop's jump rule can only fire once the
# game is scrolling), then the engine runs on a daemon worker
# thread and the tool returns the start confirmation at once.
#
# Stop: the stop word (or action "stop") sets the run's stop
# event; the engine reads its stop check every iteration (R-STOP),
# so it halts within one iteration, releases holds and stops the
# capture on every exit path (ReflexSession.run's finally), and
# the tool reports the run (iterations, jumps, p50/p95 step).
# The failsafe stop-flag file trips the same check, so the Home
# Stop button stops a reflex run too.
#
# Providers are injectable through _REFLEX_INJECT (tests point
# the frame source, capture fns, actuator, guard and preflight
# at fakes); production reads the real seams lazily, so importing
# this module never drags Win32 / numpy in on a machine without
# them. One run at a time, like play_game.
# ---------------------------------------------------------------------------

#: Injectable providers for the reflex run. Tests set keys;
#: production leaves them None and the real seams are used.
_REFLEX_INJECT = {}

_REFLEX_LOCK = threading.Lock()
_REFLEX_RUN = {
    "session": None,      # ReflexSession while a run is live
    "thread": None,       # worker thread running session.run()
    "stop_event": None,   # threading.Event the engine polls
    "game": None,         # "dino" | "clicker"
    "started_at": None,   # time.monotonic() at arm time
    "last_report": None,  # report dict of the last finished run
    "last_game": None,
}

#: Reflex games the tool can start, by the name the voice
#: command uses. The clicker's page is the shippable
#: assets/reflex_clicker.html (W-87) — resolved at open time
#: by _clicker_page_url, since its file:// URL depends on the
#: install layout (frozen <exe_dir>/assets, or the repo
#: assets/ in dev).
_REFLEX_GAMES = {
    "dino": {"display": "Dino", "title": "Dino",
             "url": "chrome://dino"},
    "clicker": {"display": "the moving-target clicker", "title": "",
                "url": None},
}


def _reflex_stop_requested() -> bool:
    """The reflex stop predicate: the failsafe stop-flag file or
    a tripped failsafe (the Home Stop button). Never raises — a
    broken check reads as stopped, never as clear."""
    try:
        from .failsafe import stop_flag_present, tripped

        return bool(stop_flag_present() or tripped())
    except Exception:  # noqa: BLE001 — fail closed toward stop
        return True


def _reflex_grab_frame():
    """One full-screen frame as a numpy array, or None with the
    reason. Production starts the threaded capture loop, polls
    for a frame, and stops it again — the session's own ROI
    capture starts afterwards, and two loops cannot run at
    once. Tests inject _REFLEX_INJECT[\"frame\"] (a callable
    returning an array, or None)."""
    injected = _REFLEX_INJECT.get("frame")
    if injected is not None:
        try:
            return injected()
        except Exception:  # noqa: BLE001 — a broken fake is no frame
            return None
    try:
        from .desktop import screen_capture
    except Exception:  # noqa: BLE001 — no capture module, no frame
        return None
    try:
        started = screen_capture.start_capture(
            monitor=1, region=None, target_fps=30)
        if not started.get("ok"):
            return None
        frame = None
        try:
            for _ in range(60):
                got = screen_capture.latest_frame()
                if isinstance(got, dict) and got.get("ok"):
                    frame = got.get("frame")
                    if frame is not None:
                        break
                time.sleep(0.05)
        finally:
            try:
                screen_capture.stop_capture()
            except Exception:  # noqa: BLE001 — the loop is stopped
                pass
        return frame
    except Exception:  # noqa: BLE001 — an unreadable screen refuses
        return None


def _observe_dino(frame):
    """Derive (roi, strip, dino_rect) from one full-screen frame
    of the Dino page, or None when the game is not visible.
    The ground line is the row with the most dark pixels (a
    long horizontal line); the dino is the dark blob above it
    in the left quarter. Rects are (x0, y0, x1, y1); the ROI is
    screen coords, the strip and dino rect are ROI-relative —
    the convention dino_rule_set and the engine use."""
    try:
        import numpy as np
    except Exception:  # noqa: BLE001 — no numpy, no observe
        return None
    try:
        arr = np.asarray(frame)
        if arr.ndim != 3 or arr.shape[0] < 60 or arr.shape[1] < 200:
            return None
        height, width = int(arr.shape[0]), int(arr.shape[1])
        gray = arr[..., :3].astype(np.float32).mean(axis=2)
        dark = gray < 100.0
        rows = dark.sum(axis=1)
        ground_y = int(np.argmax(rows))
        if int(rows[ground_y]) < int(0.30 * width):
            return None
        xs = np.nonzero(dark[ground_y])[0]
        if xs.size < 2:
            return None
        ground_x0, ground_x1 = int(xs[0]), int(xs[-1])
        # The dino: dark pixels above the ground line, left
        # quarter, up to 160 px up (it may be mid-jump).
        band_top = max(0, ground_y - 160)
        band = dark[band_top:max(band_top + 1, ground_y - 1),
                    ground_x0:ground_x0 + max(
                        50, (ground_x1 - ground_x0) // 4)]
        ys, xss = np.nonzero(band)
        if ys.size == 0:
            return None
        dino = (int(xss.min()) + ground_x0, int(ys.min()) + band_top,
                int(xss.max()) + 1 + ground_x0,
                int(ys.max()) + 1 + band_top)
        roi = (max(0, ground_x0 - 10), max(0, dino[1] - 30),
               min(width, ground_x1 + 10), min(height, ground_y + 25))
        if roi[2] - roi[0] < 200 or roi[3] - roi[1] < 40:
            return None
        # Trigger strip: ahead of the dino at ground level, wide
        # enough to see a cactus coming, narrow enough to react.
        strip = (dino[2] - roi[0] + 10, ground_y - roi[1] - 45,
                 dino[2] - roi[0] + 150, ground_y - roi[1] - 5)
        strip = (max(0, strip[0]), max(0, strip[1]),
                 min(roi[2] - roi[0], strip[2]),
                 min(roi[3] - roi[1], strip[3]))
        if strip[2] - strip[0] < 40 or strip[3] - strip[1] < 10:
            return None
        dino_rect = (dino[0] - roi[0], dino[1] - roi[1],
                     dino[2] - roi[0], dino[3] - roi[1])
        return ([int(v) for v in roi], [int(v) for v in strip],
                [int(v) for v in dino_rect])
    except Exception:  # noqa: BLE001 — an unparsable frame refuses
        return None


def _observe_clicker(frame):
    """Derive (roi, strip, template) from one full-screen frame
    of the moving-target page, or None when no single target is
    visible. The target is the one small dark blob on the page;
    the template is cropped from the frame itself, and the strip
    is the page's arena — the 60x40 box the target bounces in,
    drawn as a #6a6a6a border. The strip IS the arena because
    the engine's template-strip cap (MAX_STRIP_W/H, 60x40) is
    also the arena's size: a wider travel band would make the
    compiled rule refuse the run. No arena on screen means no
    game visible — None, honestly, rather than a strip the
    engine would refuse."""
    try:
        import numpy as np
    except Exception:  # noqa: BLE001 — no numpy, no observe
        return None
    try:
        arr = np.asarray(frame)
        if arr.ndim != 3 or arr.shape[0] < 60 or arr.shape[1] < 200:
            return None
        height, width = int(arr.shape[0]), int(arr.shape[1])
        gray = arr[..., :3].astype(np.float32).mean(axis=2)
        dark = gray < 100.0
        ys, xs = np.nonzero(dark)
        if ys.size == 0:
            return None
        x0, x1 = int(xs.min()), int(xs.max()) + 1
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        # One small target, not a page full of dark pixels.
        if x1 - x0 > 120 or y1 - y0 > 120:
            return None
        if int(dark.sum()) > int(0.05 * height * width):
            return None
        template = np.ascontiguousarray(arr[y0:y1, x0:x1])
        # The arena: the #6a6a6a (106 gray) border. Its bounding
        # box is the strip — the target's whole travel band.
        arena = (gray >= 102.0) & (gray <= 112.0)
        ay, ax = np.nonzero(arena)
        if ay.size == 0:
            return None
        sx0, sx1 = int(ax.min()), int(ax.max()) + 1
        sy0, sy1 = int(ay.min()), int(ay.max()) + 1
        # The strip must contain the target and fit the engine's
        # template-strip cap — otherwise the compiled rule
        # refuses the run, and observing a game that cannot run
        # is worse than not seeing it.
        try:
            from .desktop.reflex_loop import (
                MAX_STRIP_H as _CAP_H, MAX_STRIP_W as _CAP_W)
        except Exception:  # noqa: BLE001 — the cap is 60x40
            _CAP_W, _CAP_H = 60, 40
        if not (sx0 <= x0 and sy0 <= y0 and sx1 >= x1 and sy1 >= y1):
            return None
        if sx1 - sx0 > _CAP_W or sy1 - sy0 > _CAP_H:
            return None
        strip = (sx0, sy0, sx1, sy1)
        roi = (max(0, strip[0] - 10), max(0, strip[1] - 10),
               min(width, strip[2] + 10), min(height, strip[3] + 10))
        # The arena ROI is 80x60 (strip + 10 px margin) — the
        # old 100 px minimum was written for the wide travel
        # band the arena replaces.
        if roi[2] - roi[0] < 70 or roi[3] - roi[1] < 30:
            return None
        strip_rel = (strip[0] - roi[0], strip[1] - roi[1],
                     strip[2] - roi[0], strip[3] - roi[1])
        return ([int(v) for v in roi], [int(v) for v in strip_rel],
                template)
    except Exception:  # noqa: BLE001 — an unparsable frame refuses
        return None


def _clicker_page_url():
    """The file:// URL of the shippable clicker page (W-87):
    assets/reflex_clicker.html, resolved through the bundled
    assets root (frozen <exe_dir>/assets, or the repo assets/
    in dev). None when the page is not in this install. Never
    raises."""
    try:
        from .voice.local_assets_model import bundled_assets_dir

        root = bundled_assets_dir()
        if root is not None:
            page = root / "reflex_clicker.html"
            if page.is_file():
                return page.as_uri()
    except Exception:  # noqa: BLE001 — no page, no opener
        pass
    return None


def _reflex_open_game(game: str):
    """Open the game's page through the existing slow tier
    (launch_application in the user's real browser), or None
    when the game has no page to open. Returns the open
    result's message; the caller re-observes afterwards and
    refuses honestly when the game still is not visible."""
    spec = _REFLEX_GAMES.get(game or "")
    if spec is None:
        return None
    url = spec.get("url")
    if not url and game == "clicker":
        # W-87: the clicker's page URL is layout-dependent —
        # resolve it at open time instead of pinning it.
        url = _clicker_page_url()
    if not url:
        return None
    opener = _REFLEX_INJECT.get("open_game")
    if opener is not None:
        try:
            return opener(game)
        except Exception as exc:  # noqa: BLE001 — a broken fake
            return "the game could not be opened (%s)" % exc
    try:
        from .funnel.tools_registry import tools as _registry
        result = _registry.execute(
            "launch_application",
            {"app_name": "chrome", "arguments": url})
        if isinstance(result, dict):
            return str(result.get("result") or result.get("message")
                       or result)
        return str(result)
    except Exception as exc:  # noqa: BLE001 — the open itself failed
        return "the game could not be opened (%s)" % exc


def _reflex_report_bits(report):
    """(iterations, detail, escalation-words) for a run report
    — the shared numbers for the stop line and the status
    line. Never invented: iterations, jumps (actions fired),
    p50/p95 step, escalation reason."""
    if not isinstance(report, dict):
        return 0, "", ""
    iters = int(report.get("iterations") or 0)
    timings = report.get("timings") or {}
    stages = timings.get("stages") or {}
    step = stages.get("step_ms") or {}
    actions = timings.get("actions")
    bits = []
    if actions is not None:
        bits.append("%d jump(s)" % int(actions))
    if step:
        bits.append("step p50 %.0f ms, p95 %.0f ms"
                    % (float(step.get("p50") or 0),
                       float(step.get("p95") or 0)))
    esc = report.get("escalation")
    esc_words = ""
    if isinstance(esc, dict) and esc.get("reason"):
        esc_words = " — paused: %s" % esc.get("reason")
    elif isinstance(esc, str) and esc:
        esc_words = " — paused: %s" % esc
    return iters, (", ".join(bits) + ".") if bits else "", esc_words


def _reflex_report_summary(report, game: str) -> str:
    """One spoken line for a finished reflex run, from the
    engine report — never invented. The timing ring is the
    same numbers the 12-reflex-timing-report entry asks for."""
    if not isinstance(report, dict):
        return "No reflex run report is available."
    display = (_REFLEX_GAMES.get(game or {}) or {}).get(
        "display") or game or "the game"
    outcome = str(report.get("outcome") or "ended")
    verb = {"running": "is running", "stopped": "stopped"}.get(
        outcome, outcome)
    iters, detail, esc_words = _reflex_report_bits(report)
    return ("%s %s after %d iteration(s). %s%s"
            % (display, verb, iters, detail, esc_words)).strip()


def _run_reflex_session(session, stop_event, game: str):
    """The worker-thread run: session.run() blocks until the
    loop stops / pauses / times out, then ends the session
    (capture stopped, holds released) on every exit path.
    The finished report is stored for stop/status to read."""
    try:
        session.run()
    except Exception as exc:  # noqa: BLE001 — a driver failure
        # is a finished run with the reason, never a silent
        # thread death.
        try:
            session.end()
        except Exception:  # noqa: BLE001 — end is idempotent
            pass
        with _REFLEX_LOCK:
            if _REFLEX_RUN.get("session") is session:
                _REFLEX_RUN["session"] = None
                _REFLEX_RUN["thread"] = None
                _REFLEX_RUN["last_report"] = {
                    "outcome": "error", "iterations": 0,
                    "escalation": {"reason": str(exc)},
                    "timings": None}
                _REFLEX_RUN["last_game"] = game
        return
    report = None
    try:
        report = session.engine.report() if session.engine else None
    except Exception:  # noqa: BLE001 — no report, no summary
        report = None
    # Phase 22 (§4c/§5.2): the finished run's attempt
    # ledger + timings feed the review/report tools. Never
    # breaks the run's own reporting.
    try:
        from . import phase22_tools as _phase22
        entries = []
        if session.engine is not None and \
                getattr(session.engine, "attempts", None) is not None:
            entries = session.engine.attempts.entries()
        _phase22.note_reflex_run(game, report or {}, entries=entries)
    except Exception:  # noqa: BLE001 — noting never breaks a run
        pass
    with _REFLEX_LOCK:
        if _REFLEX_RUN.get("session") is session:
            _REFLEX_RUN["session"] = None
            _REFLEX_RUN["thread"] = None
            _REFLEX_RUN["last_report"] = report or {
                "outcome": "ended", "iterations": 0, "timings": None}
            _REFLEX_RUN["last_game"] = game


def start_reflex_run(game: str = "dino", max_seconds=300) -> str:
    """Arm a reflex run. Confirm-gated by the caller (the
    funnel confirm on the tool path) — this function never asks
    itself. Returns the start confirmation, or the plain-words
    refusal when the run cannot start. Never raises."""
    with _REFLEX_LOCK:
        running = _REFLEX_RUN.get("session")
    if running is not None:
        display = (_REFLEX_GAMES.get(_REFLEX_RUN.get("game") or {})
                   or {}).get("display") or "a reflex run"
        return (f"A reflex run is already going ({display}). "
                "Stop it first — one run at a time.")
    game = (game or "dino").strip().lower()
    spec = _REFLEX_GAMES.get(game)
    if spec is None:
        return (f"I can run the reflex loop on Dino or the "
                f"moving-target clicker — '{game}' is not one of "
                "them, so I won't start it.")
    try:
        max_seconds = int(max_seconds or 300)
    except (TypeError, ValueError):
        max_seconds = 300
    max_seconds = max(10, min(3600, max_seconds))
    observe = _observe_dino if game == "dino" else _observe_clicker
    observed = observe(_reflex_grab_frame())
    if observed is None:
        # The game is not on screen yet — open it through the
        # slow tier and look again (a few seconds for the page
        # to load). The clicker's page is the shippable
        # assets/reflex_clicker.html (W-87), opened the same way.
        opened = _reflex_open_game(game)
        if opened is None and game != "dino":
            return (f"I can't see {spec['display']} on screen — "
                    "open its page first and ask again.")
        for _ in range(10):
            time.sleep(0.5)
            observed = observe(_reflex_grab_frame())
            if observed is not None:
                break
        if observed is None:
            return (f"I opened {spec['display']} but I still can't "
                    "see the game on screen — is the game window "
                    "in front? I won't press keys into a window I "
                    "can't see.")
    try:
        from .desktop.reflex_loop import (
            default_actuator, ReflexSession, clicker_rule_set,
            dino_rule_set)
    except Exception as exc:  # noqa: BLE001 — no reflex module
        return ("I can't start the reflex loop — the reflex "
                "engine is unavailable (%s)." % exc)
    if game == "dino":
        roi, strip, dino_rect = observed
        # The rule-set factories take ROI-relative rects (the
        # engine reads ROI-cropped frames, so its frame space
        # starts at the ROI's top-left): the roi handed to the
        # factory is the frame-space rect, NOT the screen-coord
        # ROI the session passes to start_capture. Passing the
        # screen ROI here makes compile_rule_set refuse every
        # real observe (the strip sits far outside it).
        frame_roi = [0, 0, roi[2] - roi[0], roi[3] - roi[1]]
        raw = dino_rule_set(frame_roi, strip=strip,
                            dino_rect=dino_rect)
    else:
        roi, strip, template = observed
        frame_roi = [0, 0, roi[2] - roi[0], roi[3] - roi[1]]
        raw = clicker_rule_set(frame_roi, template=template,
                               strip=strip)
    stop_event = threading.Event()

    def _stop_check():
        return bool(stop_event.is_set()) or _reflex_stop_requested()

    actuator = _REFLEX_INJECT.get("actuator")
    if actuator is None:
        try:
            # M3: default_actuator() is the BackendActuator on
            # darwin (dispatches through the serving backend)
            # and the HubActuator everywhere else — the reflex
            # loop never goes through the tools/funnel (R-DISP).
            actuator = default_actuator()
        except Exception:  # noqa: BLE001 — no hub, no input
            actuator = None
    session = ReflexSession(
        raw, app="chrome", monitor=1, target_fps=60,
        title=spec.get("title") or "",
        actuator=actuator, stop_check=_stop_check,
        capture_fns=_REFLEX_INJECT.get("capture_fns"),
        guard=_REFLEX_INJECT.get("guard"),
        preflight=_REFLEX_INJECT.get("preflight"),
        clock=_REFLEX_INJECT.get("clock"),
        # The screen rect to capture: the observe's ROI. The
        # rule set's roi is the frame rect (see above) — without
        # this the session would capture the screen origin.
        region=tuple(roi))
    started = session.start()
    if not started.get("ok"):
        return ("I can't start the reflex loop — %s"
                % (started.get("reason")
                   or "the pre-flight refused."))
    if game == "dino":
        # The game sits paused until the first Space — the
        # loop's jump rule can only fire once it is scrolling.
        # One press, through the same actuator the loop uses;
        # a press Windows would not accept refuses the run
        # rather than arming a loop that can never jump.
        try:
            pressed = bool(actuator) and bool(actuator.press(
                "space", rung="scancode"))
        except Exception:  # noqa: BLE001 — a failed press refuses
            pressed = False
        if not pressed:
            try:
                session.end()
            except Exception:  # noqa: BLE001 — end is idempotent
                pass
            return ("I can't start Dino — the first key press was "
                    "not accepted, so the game would never start "
                    "moving. I stopped rather than arm a loop that "
                    "cannot play.")
    timer = threading.Timer(float(max_seconds), stop_event.set)
    thread = threading.Thread(
        target=_run_reflex_session,
        args=(session, stop_event, game), daemon=True)
    with _REFLEX_LOCK:
        _REFLEX_RUN["session"] = session
        _REFLEX_RUN["thread"] = thread
        _REFLEX_RUN["stop_event"] = stop_event
        _REFLEX_RUN["game"] = game
        _REFLEX_RUN["started_at"] = time.monotonic()
        _REFLEX_RUN["last_report"] = None
    timer.daemon = True
    timer.start()
    thread.start()
    degraded = " (degraded capture — slower than real time)" \
        if started.get("degraded") else ""
    return (f"{spec['display']} is running — the reflex loop is "
            f"armed at 60 fps and jumps the moment an obstacle "
            f"enters the trigger strip{degraded}. Say 'stop' to "
            "end it.")


def start_mastery_round(app: str, opponent: str,
                        max_seconds=300) -> str:
    """Arm one mastery round against a proof opponent (W-86).

    The round runs the opponent's moveset table through the
    reflex loop: the table's tells compile into a rule set
    (table_rule_set — one rule per tell, rule id = tell id),
    so the attempt ledger the run leaves behind carries the
    table's tell ids and the review after it has per-tell
    data. The table must exist first (practise the opponent
    to build it); a missing table or a table with no runnable
    tell refuses, naming what to practise. The table's roi is
    the capture region — practice observes full-screen, so the
    probe rects are screen coords. Confirm-gated by the
    caller (the funnel confirm on the tool path) — this
    function never asks itself. Returns the start confirmation,
    or the plain-words refusal when the round cannot start.
    Never raises.
    """
    with _REFLEX_LOCK:
        running = _REFLEX_RUN.get("session")
    if running is not None:
        display = (_REFLEX_GAMES.get(_REFLEX_RUN.get("game") or {})
                   or {}).get("display") or "a reflex run"
        return (f"A reflex run is already going ({display}). "
                "Stop it first — one run at a time.")
    app = str(app or "").strip()
    opponent = str(opponent or "").strip()
    if not app or not opponent:
        return "Name the opponent to fight — and the app it is in."
    try:
        max_seconds = int(max_seconds or 300)
    except (TypeError, ValueError):
        max_seconds = 300
    max_seconds = max(10, min(3600, max_seconds))
    try:
        from . import phase22_tools as _phase22

        table = _phase22._store().get_moveset(app, opponent)
    except Exception as exc:  # noqa: BLE001 — no store, no round
        return (f"I can't load the moveset table for {opponent} "
                f"({exc}) — practise it first.")
    if table is None:
        return (f"No moveset table for {opponent} in {app} — "
                "practise the opponent first, so the loop has "
                "tells to read.")
    try:
        from .desktop.reflex_loop import (
            default_actuator, ReflexSession, compile_rule_set,
            table_rule_set)
    except Exception as exc:  # noqa: BLE001 — no reflex module
        return ("I can't start the reflex loop — the reflex "
                "engine is unavailable (%s)." % exc)
    raw, table_errors = table_rule_set(table)
    if raw is None:
        return (f"I can't run {opponent} yet — "
                + "; ".join(table_errors or ["no tell compiled"]))
    ruleset, errors = compile_rule_set(raw)
    if ruleset is None:
        return (f"I can't run {opponent} yet — the table would not "
                "compile: " + "; ".join(errors or ["unknown error"]))
    stop_event = threading.Event()

    def _stop_check():
        return bool(stop_event.is_set()) or _reflex_stop_requested()

    actuator = _REFLEX_INJECT.get("actuator")
    if actuator is None:
        try:
            # M3: default_actuator() — see the reflex_game
            # construction above.
            actuator = default_actuator()
        except Exception:  # noqa: BLE001 — no hub, no input
            actuator = None
    game = "mastery-%s" % opponent.lower()
    session = ReflexSession(
        ruleset, app=app, monitor=1, target_fps=60,
        title=opponent,
        actuator=actuator, stop_check=_stop_check,
        capture_fns=_REFLEX_INJECT.get("capture_fns"),
        guard=_REFLEX_INJECT.get("guard"),
        preflight=_REFLEX_INJECT.get("preflight"),
        clock=_REFLEX_INJECT.get("clock"),
        # The capture region is the table's screen-space box —
        # the ruleset's own roi is frame-space (see
        # table_rule_set), so without this the session would
        # capture the screen origin.
        region=tuple(raw.get("screen_roi") or ruleset["roi"]))
    started = session.start()
    if not started.get("ok"):
        return ("I can't start the mastery round — %s"
                % (started.get("reason")
                   or "the pre-flight refused."))
    timer = threading.Timer(float(max_seconds), stop_event.set)
    thread = threading.Thread(
        target=_run_reflex_session,
        args=(session, stop_event, game), daemon=True)
    with _REFLEX_LOCK:
        _REFLEX_RUN["session"] = session
        _REFLEX_RUN["thread"] = thread
        _REFLEX_RUN["stop_event"] = stop_event
        _REFLEX_RUN["game"] = game
        _REFLEX_RUN["started_at"] = time.monotonic()
        _REFLEX_RUN["last_report"] = None
    timer.daemon = True
    timer.start()
    thread.start()
    degraded = " (degraded capture — slower than real time)" \
        if started.get("degraded") else ""
    tells = len(ruleset.get("rules") or [])
    return (f"Mastery round against {opponent} is running — "
            f"{tells} tell{'s' if tells != 1 else ''} from the "
            f"moveset table, armed at 60 fps{degraded}. Say 'stop' "
            "to end it, then 'review the round' for the per-tell "
            "numbers.")


def stop_reflex_run() -> str:
    """End the running reflex run at once. Stopping is always
    free — no confirm. Sets the stop event; the engine halts
    within one iteration and reports where it stopped. Never
    raises."""
    with _REFLEX_LOCK:
        session = _REFLEX_RUN.get("session")
        thread = _REFLEX_RUN.get("thread")
        stop_event = _REFLEX_RUN.get("stop_event")
        game = _REFLEX_RUN.get("game") or "dino"
        last = _REFLEX_RUN.get("last_report")
        last_game = _REFLEX_RUN.get("last_game")
    if session is None:
        if last:
            return ("No reflex run is going right now. Last run: "
                    + _reflex_report_summary(last, last_game or game))
        return "No reflex run is going right now."
    if stop_event is not None:
        stop_event.set()
    try:
        if session.engine is not None:
            session.engine.request_stop()
    except Exception:  # noqa: BLE001 — the event alone stops it
        pass
    if thread is not None:
        thread.join(timeout=5.0)
        if thread.is_alive():
            return ("Stopping %s — the loop halts within one "
                    "iteration and I'll report when it lands."
                    % ((_REFLEX_GAMES.get(game) or {}).get("display")
                       or game))
    with _REFLEX_LOCK:
        report = _REFLEX_RUN.get("last_report")
        report_game = _REFLEX_RUN.get("last_game") or game
    if report is None:
        return "Stopped %s." % (
            (_REFLEX_GAMES.get(game) or {}).get("display") or game)
    # The summary already says "Dino run stopped after ..." —
    # it IS the stop message, not a suffix to one.
    return _reflex_report_summary(report, report_game)


def reflex_is_running() -> tuple[bool, str | None]:
    """Structured reflex state for surfaces that need more than a
    sentence — the mini orb's game row (Wave 4, C-02): (True, game)
    while a run is live, (False, None) otherwise. Reads the same
    ``_REFLEX_RUN`` the status sentence reads, under the same lock;
    never raises. A game with no reflex loop has no toggle — the
    caller shows read-only status instead of inventing one."""
    try:
        with _REFLEX_LOCK:
            session = _REFLEX_RUN.get("session")
            game = _REFLEX_RUN.get("game")
        if session is None:
            return False, None
        return True, (str(game) if game else None)
    except Exception:  # noqa: BLE001 — unreadable reads as not running
        return False, None


def reflex_run_status() -> str:
    """The reflex run status — live while a run goes; the last
    run's summary after it ends. Never invented."""
    with _REFLEX_LOCK:
        session = _REFLEX_RUN.get("session")
        game = _REFLEX_RUN.get("game") or "dino"
        started_at = _REFLEX_RUN.get("started_at")
        last = _REFLEX_RUN.get("last_report")
        last_game = _REFLEX_RUN.get("last_game")
    if session is None:
        if last:
            return ("No reflex run is going right now. Last run: "
                    + _reflex_report_summary(last, last_game or game))
        return "No reflex run is going right now."
    display = (_REFLEX_GAMES.get(game) or {}).get("display") or game
    try:
        elapsed = time.monotonic() - (started_at or time.monotonic())
    except Exception:  # noqa: BLE001 — a broken clock still reports
        elapsed = 0.0
    report = None
    try:
        report = session.engine.report() if session.engine else None
    except Exception:  # noqa: BLE001 — no live report, no numbers
        report = None
    if report is None:
        return f"{display} — running for {elapsed:.1f} second(s)."
    iters, detail, esc_words = _reflex_report_bits(report)
    return (f"{display} — running for {elapsed:.1f} second(s), "
            f"{iters} iteration(s). {detail}{esc_words}".strip())


def reflex_game(action: str = "status", game: str = "dino",
                max_seconds: int = 300) -> str:
    """The reflex_game tool handler (Phase 12): start / stop /
    status only. The work is done by the reflex engine — this
    handler does the slow observe, the pre-flight and the arming,
    never the per-iteration loop. \"start\" is confirm-gated by
    the funnel before this runs; stopping is always free."""
    verb = (action or "").strip().lower()
    if verb == "start":
        return start_reflex_run(game or "dino", max_seconds)
    if verb == "stop":
        return stop_reflex_run()
    if verb == "status":
        return reflex_run_status()
    return _unknown_action(verb, "start, stop, status")
