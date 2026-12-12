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
try:
    from _census import CONFIRM_COUNT, EFFECTFUL_COUNT, PARAM_COUNT, TOOL_COUNT
except ImportError:
    from tests._census import CONFIRM_COUNT, EFFECTFUL_COUNT, PARAM_COUNT, TOOL_COUNT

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
        self.assertEqual(len(decls), TOOL_COUNT)  #Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # Wave 3c wiring fix (2026-12-06): 863 -> 868 — 5 new Phase 18 voice tools; Wave 2 wiring fix (2026-12-06): 862 -> 863 — stop_goal; Pin sweep (2026-12-06): 868 -> 930
        params = sum(len(d.get("parameters", {}).get("properties", {}))
                     for d in decls)
        self.assertEqual(params, PARAM_COUNT)  #Phase 10b F7/B-14 (2026-12-04): census 775/2134/388/387/171 -> 775/2137/388/387/172 — mic_control joins the confirm gate (free -> confirm); mic_control + set_process_priority + firewall_control gain a confirm schema property (in-handler confirm checks; firewall_control's schema lived in a different file and was missed in 3a18cfc, fixed in the follow-up); Phase 10d (2026-12-04): census 775/2137/388/387/172 -> 779/2162/388/391/172; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # Wave 3c wiring fix (2026-12-06): 2348 -> 2351 — 3 new props (provider on get_spend_meter, test_provider_key, delete_api_key); Wave 2 wiring fix (2026-12-06): 2337 -> 2348 — stop_goal (1 prop; re-bases the stale 2337 pin, live was 2347 at the 421f0a9 merge); Pin sweep (2026-12-06): 2351 -> 2461
        effectful = [d for d in decls
                     if d["name"] not in gate._READ_ONLY_TOOLS]
        self.assertEqual(len(effectful), EFFECTFUL_COUNT)  #Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 18 §5e (2026-12-05): census 779/2162/388/391/172 -> 780/2165/388/392/173 — my_data added (T2, confirm-gated, effectful, 3 props); Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # Wave 3c wiring fix (2026-12-06): 450 -> 452 — delete_api_key + disconnect_google (2 new effectful); Wave 2 wiring fix (2026-12-06): 449 -> 450 — stop_goal; Pin sweep (2026-12-06): 452 -> 493; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892 — NG-1 + NG-3
        confirm = [d for d in decls
                   if d["name"] in gate._CONFIRM_GATE_TOOLS]
        self.assertEqual(len(confirm), CONFIRM_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 228 -> 230 — delete_api_key (T3) + disconnect_google (T3); Phase 10b F7 (2026-12-04): confirm_gated 171 -> 172 — mic_control joins the confirm gate (free -> confirm).; Phase 18 §5e (2026-12-05): census 779/2162/388/391/172 -> 780/2165/388/392/173 — my_data added (T2, confirm-gated, effectful, 3 props); Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 230 -> 261; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892 — NG-1 + NG-3


if __name__ == "__main__":
    unittest.main()
