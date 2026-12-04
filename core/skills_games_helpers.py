"""Shared store helpers for the skills_games pack.

The data/games.json store (plans/snippets load discipline) plus the
shared result-finishing helpers every game tool uses. Dependency
bottom of the split: helpers <- classic, word, quiz <- facade.
"""

import json
import os
import tempfile
import threading
from pathlib import Path


_GAME_KEYS = ("tic_tac_toe", "hangman", "number_guess", "trivia_quiz",
              "word_game")

# D-08: one lock spanning the load-through-save of the shared
# games file, so two concurrent game saves can't interleave.
_GAMES_LOCK = threading.Lock()


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _valid_tic_tac_toe(state: dict) -> bool:
    board = state.get("board")
    if not isinstance(board, list) or len(board) != 9:
        return False
    if not all(isinstance(cell, str) for cell in board):
        return False
    return isinstance(state.get("over", False), bool)


def _valid_hangman(state: dict) -> bool:
    word = state.get("word")
    tried = state.get("tried")
    if not isinstance(word, str) or not word:
        return False
    if not isinstance(tried, list) or not all(
            isinstance(ch, str) for ch in tried):
        return False
    return isinstance(state.get("over", False), bool)


def _valid_number_guess(state: dict) -> bool:
    if not _is_int(state.get("secret")):
        return False
    guesses = state.get("guesses")
    if not isinstance(guesses, list) or not all(
            _is_int(g) for g in guesses):
        return False
    return isinstance(state.get("over", False), bool)


def _valid_trivia_quiz(state: dict) -> bool:
    questions = state.get("questions")
    if not isinstance(questions, list) or not questions:
        return False
    for q in questions:
        if not isinstance(q, dict):
            return False
        choices = q.get("choices")
        if not isinstance(q.get("q"), str):
            return False
        if not isinstance(choices, list) or not choices or not all(
                isinstance(c, str) for c in choices):
            return False
        if not isinstance(q.get("correct"), str) \
                or q["correct"] not in choices:
            return False
    index = state.get("index")
    score = state.get("score")
    if not _is_int(index) or not 0 <= index <= len(questions):
        return False
    return _is_int(score) and score >= 0


def _valid_word_game(state: dict) -> bool:
    target = state.get("target")
    guesses = state.get("guesses")
    if not isinstance(target, str) or len(target) != 5:
        return False
    if not isinstance(guesses, list) or not all(
            isinstance(g, str) and len(g) == 5 for g in guesses):
        return False
    return isinstance(state.get("over", False), bool)


# D-07: per-game shape each handler relies on. _load_games drops
# entries that fail their shape (with the disclosure note) so a
# corrupt games.json entry reads as "no game in progress"
# instead of crashing the tool on state["index"] / target[i].
_GAME_VALIDATORS = {
    "tic_tac_toe": _valid_tic_tac_toe,
    "hangman": _valid_hangman,
    "number_guess": _valid_number_guess,
    "trivia_quiz": _valid_trivia_quiz,
    "word_game": _valid_word_game,
}


def _store_path() -> Path:
    """Where game state lives: the app's data dir (core/config.py's
    DATA_DIR), resolved lazily so tests can point it at a temp dir."""
    from .config import DATA_DIR

    return DATA_DIR / "games.json"


def _load_games() -> tuple[dict, str]:
    """(games, disclosure_note).

    Missing file -> empty, no note. Corrupt file (unreadable, invalid
    JSON, or not a JSON object) -> empty with a note so the caller can
    disclose that saved games were lost. Entries that aren't dicts
    (or aren't known game keys) are dropped and counted in the note.
    Entries whose shape doesn't match what their game reads
    (a short word-game target, a quiz round without questions or
    index) are dropped the same way — a malformed entry reads as
    no game in progress, never as a crash.
    """
    path = _store_path()
    with _GAMES_LOCK:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}, ""
        except Exception:  # noqa: BLE001 — corrupt state must never crash a tool
            return {}, ("Note: the saved games file (data/games.json) "
                        "couldn't be read — it looks damaged, so I'm "
                        "starting fresh.")
        if not isinstance(data, dict):
            return {}, ("Note: the saved games file (data/games.json) "
                        "couldn't be read — it looks damaged, so I'm "
                        "starting fresh.")
        games: dict = {}
        dropped = 0
        for key, value in data.items():
            if key in _GAME_KEYS and isinstance(value, dict) \
                    and _GAME_VALIDATORS[key](value):
                games[key] = value
            else:
                dropped += 1
    note = ""
    if dropped:
        note = (f"Note: skipped {dropped} invalid saved game "
                f"entr{'y' if dropped == 1 else 'ies'} that couldn't "
                "be read.")
    return games, note


def _save_games(games: dict) -> bool:
    """Write the whole store atomically (unique temp file +
    os.replace, under the games lock). False when the write
    failed."""
    path = _store_path()
    with _GAMES_LOCK:
        tmp_path = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                dir=str(path.parent), prefix=path.name + ".",
                suffix=".tmp")
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(games, indent=2,
                                        ensure_ascii=False))
            os.replace(tmp_path, path)
            return True
        except Exception:  # noqa: BLE001
            try:
                if tmp_path is not None:
                    tmp_path.unlink(missing_ok=True)
            except Exception:  # noqa: BLE001 — cleanup is best-effort
                pass
            return False


def _finish(body: str, games: dict, note: str, dirty: bool) -> str:
    """Persist (when dirty) and append any disclosures to a result."""
    if dirty and not _save_games(games):
        body += ("\n\n(Warning: I couldn't save the game state — "
                 "this game may not survive a restart.)")
    if note:
        body += f"\n\n{note}"
    return body


def _unknown_action(action: str, verbs: str) -> str:
    return (f"I don't know the action '{action}' — for this game "
            f"use one of: {verbs}.")
