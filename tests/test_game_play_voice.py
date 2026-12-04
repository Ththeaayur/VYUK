"""Phase 9b — composition + voice (plan §6).

Headless tests for the play_game tool's classification, gate,
routing and session surface — all on fake sessions and the live
registry, nothing here captures a screen or clicks a real
window:

- classification: play_game is effectful and confirm-gated
  (start asks every time; stop is always free; status is a
  read of the session record), $0 by design (no money, no
  network, no other humans — the profile is single-player).
- gate: start refuses without a confirm (via
  _needs_confirmation, with a user-started session, the
  snapshot test's session shape); stop and status never ask.
- session: stop sets the stop flag and reports where the
  session stopped; _end_session releases the session and
  writes the ledger (to a patched tmp dir, never the tree);
  status reports verified moves + timings from the
  transcript, never from memory.
- routing: "play Minesweeper" ranks play_game above
  play_music by keyword score; an unknown game and an
  online-mode request are refused by name; a second session
  while one runs is refused.
- census: 775 tools / 2134 params after Phase 9b.
"""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import skills_games  # noqa: E402
from core.funnel import tools_gate as gate  # noqa: E402
from core.funnel.tool_classification import (  # noqa: E402
    _FREE_BY_DESIGN,
    classify_call,
)
from core.funnel.tools_registry import tools as registry  # noqa: E402
from core.funnel.toolbox import rank_tools_keyword  # noqa: E402


class TestPlayGameClassification(unittest.TestCase):
    def test_effectful_and_confirm_gated(self):
        self.assertIn("play_game", gate._CONFIRM_GATE_TOOLS)
        self.assertNotIn("play_game", gate._READ_ONLY_TOOLS)
        self.assertNotIn("play_game", _FREE_BY_DESIGN)

    def test_start_gates_stop_and_status_do_not(self):
        self.assertTrue(
            classify_call("play_game",
                          {"action": "start"}).needs_confirmation)
        self.assertFalse(
            classify_call("play_game",
                          {"action": "stop"}).needs_confirmation)
        status = classify_call("play_game", {"action": "status"})
        self.assertFalse(status.needs_confirmation)
        self.assertTrue(status.is_read)

    def test_start_refuses_without_confirm(self):
        # Gate-leg checks run with a user-started, unlocked
        # session (the classification snapshot's session shape):
        # only the confirm gate itself may refuse the start.
        gate.set_session_provenance("user")
        try:
            self.assertTrue(gate._needs_confirmation(
                "play_game", {"action": "start"}))
            self.assertFalse(gate._needs_confirmation(
                "play_game", {"action": "stop"}))
            self.assertFalse(gate._needs_confirmation(
                "play_game", {"action": "status"}))
        finally:
            gate.set_session_provenance("unknown")

    def test_declaration_says_zero_cost(self):
        decl = next(d for d in registry.get_declarations()
                    if d["name"] == "play_game")
        self.assertIn("never spends money", decl["description"])
        self.assertEqual(set(decl["parameters"]["properties"]),
                         {"action", "game"})


class _FakeSessionMixin:
    """Inject a fake running session into the driver, restored
    afterwards; the ledger goes to a tmp dir, never the tree."""

    def setUp(self):
        super().setUp()
        self._tmpdir = tempfile.mkdtemp(prefix="vyuk-game-test-")
        self._real_session_dir = skills_games._session_dir
        tmp = Path(self._tmpdir)
        skills_games._session_dir = lambda: tmp
        self._real_state = skills_games._SESSION.get("state")
        self._real_summary = skills_games._SESSION.get("last_summary")
        profile = skills_games.GAME_PROFILES["minesweeper-classic"]
        found = {"ok": True, "rect": (0, 0, 288, 288), "pid": 1234,
                 "title": "Minesweeper"}
        self.state = skills_games._new_chain_state(
            profile, found, "voice-test-1")
        self.state["moves_played"] = 3
        self.state["moves"] = [
            {"turn": 1, "action": "reveal", "row": 4, "col": 4,
             "point": [144, 144],
             "predicted": {"from": "covered", "to": "revealed"},
             "verified": True},
        ]
        self.state["timings"] = [
            {"move": 1, "capture_ms": 120.0, "parse_ms": 45.0,
             "decide_ms": 3.0, "act_ms": 60.0, "verify_ms": 180.0,
             "total_ms": 408.0},
        ]
        self.state["board"] = [["covered"] * 9 for _ in range(9)]
        self.state["board"][4][4] = "revealed 1"
        with skills_games._SESSION_LOCK:
            skills_games._SESSION["state"] = self.state

    def tearDown(self):
        with skills_games._SESSION_LOCK:
            skills_games._SESSION["state"] = self._real_state
            skills_games._SESSION["last_summary"] = self._real_summary
        skills_games._session_dir = self._real_session_dir
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        super().tearDown()


class TestPlayGameSession(_FakeSessionMixin, unittest.TestCase):
    def test_stop_halts_and_reports(self):
        line = skills_games.play_game("stop")
        self.assertIn("Stopping Microsoft Minesweeper (Classic)",
                      line)
        self.assertIn("3 verified move(s)", line)
        # The stop flag is set; the driver halts on its next
        # tick and the session thread releases the slot.
        self.assertTrue(self.state["stop_requested"])

    def test_end_session_releases_and_writes_ledger(self):
        reports = []
        summary = skills_games._end_session(
            self.state, "stopped", "stopped by the user",
            reports.append)
        self.assertIn("3 verified move(s)", summary)
        self.assertFalse(skills_games.game_session_active())
        self.assertEqual(reports, [summary])
        ledger_path = Path(self._tmpdir) / "voice-test-1.json"
        self.assertTrue(ledger_path.exists())
        import json

        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        self.assertEqual(ledger["outcome"], "stopped")
        self.assertEqual(ledger["moves_played"], 3)
        self.assertEqual(len(ledger["moves"]), 1)
        self.assertNotIn("frame", json.dumps(ledger))

    def test_status_reports_moves_and_timings(self):
        line = skills_games.play_game("status")
        self.assertIn("Microsoft Minesweeper (Classic)", line)
        self.assertIn("3 verified move(s)", line)
        self.assertIn("1 timed move(s)", line)
        self.assertIn("median 408 ms", line)
        self.assertIn("budget 1,000 ms", line)

    def test_second_session_while_one_runs_is_refused(self):
        line = skills_games.play_game("start")
        self.assertIn("already running", line)
        self.assertTrue(skills_games.game_session_active())


class TestPlayGameRefusals(unittest.TestCase):
    def test_unknown_game_refused_by_name(self):
        line = skills_games.play_game("start", game="chess")
        self.assertIn("chess", line.lower())
        self.assertIn("approved profile", line.lower())
        self.assertFalse(skills_games.game_session_active())

    def test_online_mode_request_refused(self):
        parsed = skills_games.matches_game_play_command(
            "play Minesweeper online")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["action"], "refuse")
        self.assertIn("online", parsed["reason"].lower())

    def test_adventure_mode_request_refused(self):
        parsed = skills_games.matches_game_play_command(
            "play Minesweeper adventure mode")
        self.assertEqual(parsed["action"], "refuse")
        self.assertIn("Adventure", parsed["reason"])


class TestPlayGameRouting(unittest.TestCase):
    def test_play_minesweeper_ranks_above_play_music(self):
        ranked = rank_tools_keyword(registry, "play Minesweeper")
        # The game-vs-music negative pair (ROUTE-01) pushes
        # play_music out of the ranking for a game query, so
        # play_game leads outright — not merely ahead of it.
        self.assertEqual(ranked[0], "play_game")
        self.assertNotIn("play_music", ranked)

    def test_play_music_still_ranks_first_for_music(self):
        ranked = rank_tools_keyword(registry, "play music")
        self.assertIn("play_music", ranked)
        self.assertLess(ranked.index("play_music"),
                        ranked.index("play_game")
                        if "play_game" in ranked else 99)


class TestPlayGameCensus(unittest.TestCase):
    def test_census_pins(self):
        decls = registry.get_declarations()
        self.assertEqual(len(decls), 775)
        params = sum(len(d.get("parameters", {}).get("properties", {}))
                     for d in decls)
        self.assertEqual(params, 2147)
        effectful = [d for d in decls
                     if d["name"] not in gate._READ_ONLY_TOOLS]
        self.assertEqual(len(effectful), 387)
        confirm = [d for d in decls
                   if d["name"] in gate._CONFIRM_GATE_TOOLS]
        self.assertEqual(len(confirm), 172)


if __name__ == "__main__":
    unittest.main()
