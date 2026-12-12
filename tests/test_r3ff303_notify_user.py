"""Round-3 section F fix F-F303 — notify_user is confirm-gated.

A toast pops on the user's screen outside the conversation, so
every notify_user call asks first. Membership in
_CONFIRM_GATE_TOOLS also bars the always-allow shortcut
structurally. The "output to user" siblings stay free — speech
is the reply channel itself.

Stdlib unittest only. Gate-leg checks run with taint cleared and
a user-started, unlocked session (clean-session semantics), the
same shape as the section-F audit's slice-3 harness: the REAL
funnel with a controllable confirm handler registered on the
voice_assistant.core.confirm_gate identity (the module identity
the live session uses).
"""
from __future__ import annotations
try:
    from _census import CONFIRM_COUNT
except ImportError:
    from tests._census import CONFIRM_COUNT

import json
import pathlib
import types
import unittest

try:
    from core import confirm_gate, injection
    from core.config import config as app_config
    from core.confirm_gate_allowlist import (
        _in_allowlistable_base, is_allowlistable)
    from core.funnel import tools_gate as tools_mod
    from core.funnel import tools_registry as registry_mod
    from core.funnel.tool_classification import (
        _CONFIRM_GATE_TOOLS, _FREE_BY_DESIGN, classify)
    from core.funnel.tools_gate import _needs_confirmation
except Exception as exc:  # noqa: BLE001 — missing dep: skip, not error
    raise unittest.SkipTest(f"core modules unavailable: {exc}")

ROOT = pathlib.Path(__file__).resolve().parent.parent
_SNAPSHOT = ROOT / "tests" / "_classification_snapshot.json"
ARGS = {"title": "probe", "message": "probe notification xyz"}


def _clean_session(testcase):
    tools_mod.set_session_provenance("user")
    app_config.session_provenance_lock = False
    injection.clear_taint(force=True)
    confirm_gate.clear_handler()
    testcase.addCleanup(confirm_gate.clear_handler)


class TestNotifyUserGate(unittest.TestCase):
    def test_notify_user_is_confirm_gated(self):
        _clean_session(self)
        self.assertIn("notify_user", _CONFIRM_GATE_TOOLS)
        self.assertNotIn("notify_user", _FREE_BY_DESIGN)
        self.assertEqual(classify("notify_user"), "confirm")
        self.assertTrue(_needs_confirmation("notify_user", ARGS))

    def test_gate_set_has_169(self):
        _clean_session(self)
        self.assertEqual(len(_CONFIRM_GATE_TOOLS), CONFIRM_COUNT)  #Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7 (2026-12-04): confirm_gated 171 -> 172 — mic_control joins the confirm gate (free -> confirm).; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 228 -> 230 — delete_api_key (T3) + disconnect_google (T3); Pin sweep (2026-12-06): 230 -> 261

    def test_snapshot_entry_is_confirm_gated(self):
        snap = json.loads(_SNAPSHOT.read_text(encoding="utf-8"))
        self.assertEqual(
            snap["notify_user"],
            {"confirm": True, "free": None, "read": False})

    def test_no_handler_means_not_confirmed(self):
        _clean_session(self)
        out = registry_mod.tools.execute("notify_user", dict(ARGS))
        self.assertEqual(out.get("kind"), "not_confirmed", str(out))
        self.assertIn(out.get("status"), ("refused", "error"))

    def test_explicit_deny_means_not_confirmed(self):
        _clean_session(self)
        consulted = []
        confirm_gate.register_handler(
            lambda n, s: consulted.append((n, s)) or False)
        out = registry_mod.tools.execute("notify_user", dict(ARGS))
        self.assertTrue(consulted, "the confirm ask never happened")
        self.assertEqual(out.get("kind"), "not_confirmed", str(out))

    def test_approved_call_dispatches_to_real_handler(self):
        _clean_session(self)
        consulted = []
        confirm_gate.register_handler(
            lambda n, s: consulted.append((n, s)) or True)
        out = registry_mod.tools.execute("notify_user", dict(ARGS))
        self.assertTrue(consulted, "the confirm ask never happened")
        self.assertEqual(out.get("status"), "success", str(out))
        text = str(out.get("result") or out.get("message") or "")
        # On Linux the real handler runs and honestly reports the
        # platform limit — the dispatch is proven by its own text.
        self.assertIn("Toast notifications need Windows", text)

    def test_no_standing_grant_can_cover_it(self):
        _clean_session(self)
        self.assertFalse(_in_allowlistable_base("notify_user"))
        self.assertFalse(is_allowlistable("notify_user"))

    def test_sibling_speech_stays_free(self):
        _clean_session(self)
        self.assertFalse(
            _needs_confirmation("speak_text", {"text": "hello"}))
        self.assertEqual(classify("speak_text"), "free")

    def test_read_still_asks_nothing(self):
        _clean_session(self)
        self.assertEqual(classify("get_current_time_date"), "read")
        self.assertFalse(
            _needs_confirmation("get_current_time_date", {}))

    def test_whole_class_pin(self):
        # Every tool that classifies confirm is exactly the gate
        # set: no second, silent gate list can drift off it.
        _clean_session(self)
        names = [d["name"]
                 for d in registry_mod.tools.get_declarations()]
        confirmed = {n for n in names if classify(n) == "confirm"}
        self.assertEqual(confirmed, set(_CONFIRM_GATE_TOOLS))
        self.assertEqual(len(confirmed), CONFIRM_COUNT)  # Wave 3c wiring fix (2026-12-06): 228 -> 230 — delete_api_key (T3) + disconnect_google (T3); INTENTIONAL; Stage 0 features batch 2 (Group E, 2026-11-22): 167 -> 169 — find_free_slots, snooze_email, cancel_calendar_event, reschedule_calendar_event added; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7 (2026-12-04): confirm_gated 171 -> 172 — mic_control joins the confirm gate (free -> confirm).; Phase 18 §5e (2026-12-05): census 779/2162/388/391/172 -> 780/2165/388/392/173 — my_data added (T2, confirm-gated, effectful, 3 props); Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 230 -> 261; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892 — NG-1 + NG-3


if __name__ == "__main__":
    unittest.main()
