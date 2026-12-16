"""GAPS-9 suite: the companion server routes through the funnel.

The phone is another caller of the funnel, not a second front door:
every phone action that has a funnel tool runs through
ToolRegistry.execute (same confirm gate, money guard, ledger,
receipt); the two server-side actions (screen, files) leave an
activity-log line each; /api/status is server-state introspection.

SAFETY: the power and lock tests run ONLY on a tree where the
funnel routing is present (module-level _FUNNEL_ROUTED). On the
backup the routing is absent and driving /api/power would call
the raw power_control — a real shutdown. Those tests SKIP there;
the other live tests FAIL there, which is the expected backup
shape (the new suite does not exist in the backup).
"""
try:
    from _census import PARAM_COUNT, TOOL_COUNT
except ImportError:
    from tests._census import PARAM_COUNT, TOOL_COUNT

import io
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..")))

from core.funnel import tools_gate as _tools_gate  # noqa: E402
from core import injection

_COMPANION_SRC = open(os.path.join(
    os.path.dirname(__file__), "..", "core", "companion.py"),
    encoding="utf-8").read()
_FUNNEL_ROUTED = '_funnel_call("power_control"' in _COMPANION_SRC


class _FakeHeaders(dict):
    def get(self, key, default=None):  # noqa: D102
        return super().get(key, default)


def _drive(session, token, handler_name, body=None, query="/api/x"):
    """Drive one real handler method with a fake HTTP envelope."""
    from core import companion as _comp

    raw = json.dumps(body or {}).encode() if body is not None else b""
    h = _comp._CompanionHandler.__new__(_comp._CompanionHandler)
    h.client_address = ("127.0.0.1", 54321)
    h.server = type("S", (), {"session": session})()
    h.headers = _FakeHeaders({
        "Content-Length": str(len(raw)),
        "Cookie": f"vyuk-companion={token}",
    })
    h.path = query
    h.rfile = io.BytesIO(raw)
    h.wfile = io.BytesIO()
    h.request_version = "HTTP/1.1"
    h.close_connection = True
    sent = {"status": None, "headers": {}}

    def _resp(code, _msg=None):
        sent["status"] = code

    def _hdr(key, value):
        sent["headers"][key] = value

    h.send_response = _resp  # type: ignore[method-assign]
    h.send_header = _hdr  # type: ignore[method-assign]
    h.end_headers = lambda: None  # type: ignore[method-assign]
    getattr(h, handler_name)()
    return sent["status"], h.wfile.getvalue().decode("utf-8", "replace")


def _activity():
    path = os.path.join(os.path.dirname(__file__), "..",
                        "data", "activity.log")
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


class CompanionFunnelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from core import companion as _comp
        from core.funnel.tools_registry import tools as _tools

        cls._comp = _comp
        cls._tools = _tools
        cls.fixture = tempfile.mkdtemp(prefix="gaps9-files-")
        with open(os.path.join(cls.fixture, "hello.txt"), "w",
                  encoding="utf-8") as f:
            f.write("hello from the fixture\n")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.fixture, ignore_errors=True)

    def setUp(self):
        injection.clear_taint(force=True)
        self.session = self._comp.get_session()
        ok, msg = self.session.start(port=0, files_root=self.fixture)
        if not ok:
            self.skipTest(f"companion would not start: {msg}")
        # Loophole batch 4: the speaker lock defaults ON, so a
        # session with no provenance ("unknown") now gates every
        # state-changing tool — the companion routes through the
        # real funnel, so its legs would refuse instead of
        # routing. These legs measure the routing, so they run
        # in a user-started session (set after the skip point,
        # so a skipped leg leaves provenance untouched).
        _tools_gate.set_session_provenance("user")
        self.token = self.session.issue_token("127.0.0.1")
        self.calls = []
        self._real_execute = self._tools.execute

        def _spy(name, args, *a, **k):
            self.calls.append((name, dict(args)))
            return self._real_execute(name, args, *a, **k)

        self._tools.execute = _spy  # type: ignore[method-assign]
        self._activity_before = _activity()

    def tearDown(self):
        _tools_gate.set_session_provenance("unknown")
        self._tools.execute = self._real_execute  # type: ignore[method-assign]
        try:
            self.session.stop()
        except Exception:  # noqa: BLE001 — stop must never fail a test
            pass

    def _new_activity(self):
        return _activity()[len(self._activity_before):]

    # -- static: the bypass is gone -------------------------------------
    def test_no_direct_calls(self):
        for needle in [
            "_ci.mouse_control(", "_ci.type_text(", "_ci.press_hotkey(",
            "_cs.media_control(", "_vol.set_volume_level(",
            "_cs.write_clipboard(", "pyperclip.paste(",
            "power_control(action, confirm=True)",
            "def _lock_workstation",
        ]:
            self.assertNotIn(needle, _COMPANION_SRC, needle)
        for tool in ["mouse_control", "type_text", "press_hotkey",
                     "media_control", "set_volume_level", "read_clipboard",
                     "write_clipboard", "lock_screen", "power_control"]:
            self.assertIn(f'"{tool}"', _COMPANION_SRC, tool)

    def test_census_unchanged(self):
        decls = self._tools.get_declarations()
        self.assertEqual(len(decls), TOOL_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 863 -> 868 — 5 new Phase 18 voice tools; Wave 2 wiring fix (2026-12-06): 862 -> 863 — stop_goal; Click-anywhere (2026-11-14): 754 -> 755 — one new tool click_anywhere; field-check fix #32 (2026-11-18): 755 -> 756 — one new tool run_anticipation_routine; round-3 fix #4 (2026-11-19): 756 -> 757 — one new tool run_plan; round-3 fix Q6 (2026-11-19): 757 -> 758 — one new tool get_morning_briefing; Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 868 -> 930
        self.assertEqual(len({d["name"] for d in decls}), TOOL_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 863 -> 868 — 5 new Phase 18 voice tools; Wave 2 wiring fix (2026-12-06): 862 -> 863 — stop_goal; Click-anywhere (2026-11-14): 754 -> 755 — one new tool click_anywhere; field-check fix #32 (2026-11-18): 755 -> 756 — one new tool run_anticipation_routine; round-3 fix #4 (2026-11-19): 756 -> 757 — one new tool run_plan; round-3 fix Q6 (2026-11-19): 757 -> 758 — one new tool get_morning_briefing; Stage 0 features batch 2 (Group E, 2026-11-22): 758 -> 762 — find_free_slots, snooze_email, cancel_calendar_event, reschedule_calendar_event added; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 868 -> 930; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892 — NG-1 + NG-3
        self.assertEqual(
            sum(len(d["parameters"]["properties"]) for d in decls), PARAM_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 2348 -> 2351 — 3 new props (provider on get_spend_meter, test_provider_key, delete_api_key); Wave 2 wiring fix (2026-12-06): 2337 -> 2348 — stop_goal; GAPS-20 loopback-meeting pack (2026-11-13): 2063 -> 2064 — start_meeting gains system_audio; Click-anywhere (2026-11-14): 2064 -> 2073 — click_anywhere's 9 properties; RET-2 (2026-11-15): 2073 -> 2076 — scheduled_agents gains 3 properties (name, steps, schedule); Voice-control batch (2026-11-16): 2076 -> 2077 — click_anywhere gains confirm (C4 ask resolver); field-check fix #32 (2026-11-18): 2077 -> 2078 — one new tool run_anticipation_routine; round-3 fix #4 (2026-11-19): 2078 -> 2079 — one new tool run_plan; Stage 0 features batch 2 (Group E, 2026-11-22): 2079 -> 2095 — find_free_slots, snooze_email, cancel_calendar_event, reschedule_calendar_event added; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): params pin was stale at 2159 since Phase 10b F7/B-14 (live 2162 on fb5b09a, verified by named-stash pristine run) — now 2168 (14a +6); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 2351 -> 2461; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892, 808 -> 933 — NG-1 + NG-3

    # -- live: free actions drive the funnel -----------------------------
    def test_type_routes_through_funnel(self):
        status, _ = _drive(self.session, self.token, "_post_type",
                           {"text": "gaps9-proof"})
        self.assertEqual(status, 200)
        self.assertIn(("type_text", {"text": "gaps9-proof"}), self.calls)
        self.assertIn("type_text", self._new_activity())

    def test_key_routes_through_funnel(self):
        status, _ = _drive(self.session, self.token, "_post_key",
                           {"keys": "ctrl+c"})
        self.assertEqual(status, 200)
        self.assertIn(("press_hotkey", {"keys": "ctrl+c"}), self.calls)
        self.assertIn("press_hotkey", self._new_activity())

    def test_media_routes_through_funnel(self):
        status, _ = _drive(self.session, self.token, "_post_media",
                           {"action": "play_pause"})
        self.assertEqual(status, 200)
        self.assertIn(("media_control", {"action": "play_pause"}),
                      self.calls)
        self.assertIn("media_control", self._new_activity())
        self.calls.clear()
        status, _ = _drive(self.session, self.token, "_post_media",
                           {"percent": 50})
        self.assertEqual(status, 200)
        self.assertIn(("set_volume_level", {"percent": 50}), self.calls)

    def test_clipboard_write_routes_through_funnel(self):
        status, _ = _drive(self.session, self.token, "_post_clipboard",
                           {"text": "gaps9"})
        self.assertEqual(status, 200)
        self.assertIn(("write_clipboard", {"text": "gaps9"}), self.calls)
        self.assertIn("write_clipboard", self._new_activity())

    def test_clipboard_read_routes_through_funnel(self):
        status, payload = _drive(self.session, self.token, "_get_clipboard")
        self.assertEqual(status, 200)
        self.assertIn(("read_clipboard", {}), self.calls)
        self.assertIn("read_clipboard", self._new_activity())
        self.assertIn('"text":', payload)

    def test_touch_scroll_routes_through_funnel(self):
        status, _ = _drive(self.session, self.token, "_post_touch",
                           {"action": "scroll", "amount": 3})
        self.assertEqual(status, 200)
        self.assertIn(("mouse_control",
                       {"action": "scroll", "amount": 3}), self.calls)
        self.assertIn("mouse_control", self._new_activity())

    # -- live: confirm-gated actions fail closed, then run when approved --
    def test_shutdown_without_phone_confirm_refused_pre_funnel(self):
        if not _FUNNEL_ROUTED:
            self.skipTest("no funnel routing on this tree")
        status, payload = _drive(self.session, self.token, "_post_power",
                                 {"action": "shutdown"})
        self.assertEqual(status, 400)
        self.assertEqual(self.calls, [])
        self.assertIn("tap it again", payload)

    def test_shutdown_fail_closed_without_desktop_handler(self):
        if not _FUNNEL_ROUTED:
            self.skipTest("no funnel routing on this tree")
        status, payload = _drive(
            self.session, self.token, "_post_power",
            {"action": "shutdown", "confirm": True})
        self.assertEqual(status, 400)
        self.assertIn(("power_control",
                       {"action": "shutdown", "confirm": True}), self.calls)
        self.assertIn("needs the user's OK", payload)
        self.assertIn("not confirmed", self._new_activity())

    def test_approved_shutdown_dispatches_with_stubbed_leaf(self):
        if not _FUNNEL_ROUTED:
            self.skipTest("no funnel routing on this tree")
        from core import confirm_gate as _cg

        saw = []
        orig = self._tools._tools["power_control"]["handler"]
        self._tools._tools["power_control"]["handler"] = (
            lambda action, confirm=False: saw.append(
                (action, confirm)) or "stubbed: shutdown scheduled")
        try:
            _cg.register_handler(lambda *a, **k: True)
            try:
                status, payload = _drive(
                    self.session, self.token, "_post_power",
                    {"action": "shutdown", "confirm": True})
            finally:
                _cg.clear_handler()
        finally:
            self._tools._tools["power_control"]["handler"] = orig
        self.assertEqual(saw, [("shutdown", True)])
        self.assertEqual(status, 200)
        self.assertIn("stubbed", payload)

    def test_lock_routes_through_funnel_with_stubbed_leaf(self):
        if not _FUNNEL_ROUTED:
            self.skipTest("no funnel routing on this tree")
        saw = []
        orig = self._tools._tools["lock_screen"]["handler"]
        self._tools._tools["lock_screen"]["handler"] = (
            lambda: saw.append(True) or "stubbed: locked")
        try:
            status, payload = _drive(self.session, self.token, "_post_power",
                                     {"action": "lock"})
        finally:
            self._tools._tools["lock_screen"]["handler"] = orig
        self.assertEqual(saw, [True])
        self.assertEqual(status, 200)
        self.assertIn("stubbed", payload)

    # -- live: server-side actions leave their trail ---------------------
    def test_file_list_and_download_audited(self):
        status, payload = _drive(self.session, self.token, "_list_files",
                                 query="/api/files?path=")
        self.assertEqual(status, 200)
        self.assertEqual(self.calls, [])
        self.assertIn("hello.txt", payload)
        self.assertIn("companion_files", self._new_activity())
        self.assertIn("listed", self._new_activity())
        status, payload = _drive(
            self.session, self.token, "_download_file",
            query="/api/files/download?path=hello.txt")
        self.assertEqual(status, 200)
        self.assertEqual(self.calls, [])
        self.assertIn("hello from the fixture", payload)
        self.assertIn("downloaded hello.txt", self._new_activity())

    def test_screen_first_frame_logged_once(self):
        real_capture = self.session.capture_frame
        self.session.capture_frame = (
            lambda: (b"\xff\xd8\xff\xe0fake-jpeg", None))
        try:
            self.session.screen_logged = False
            status, _ = _drive(self.session, self.token, "_get_screen")
            status2, _ = _drive(self.session, self.token, "_get_screen")
        finally:
            self.session.capture_frame = real_capture
        self.assertEqual(status, 200)
        self.assertEqual(status2, 200)
        self.assertEqual(self.calls, [])
        self.assertEqual(self._new_activity().count("companion_screen"), 1)

    def test_status_calls_no_funnel_tool(self):
        status, payload = _drive(self.session, self.token, "_get_status")
        self.assertEqual(status, 200)
        self.assertEqual(self.calls, [])
        self.assertIn("running", payload)

    # -- live: the pairing gate and validation still hold ----------------
    def test_unpaired_request_refused(self):
        status, payload = _drive(self.session, "bogus-token", "_post_type",
                                 {"text": "nope"})
        self.assertEqual(status, 401)
        self.assertEqual(self.calls, [])
        self.assertIn("Not paired", payload)

    def test_unknown_touch_action_refused_pre_funnel(self):
        status, payload = _drive(self.session, self.token, "_post_touch",
                                 {"action": "teleport"})
        self.assertEqual(status, 400)
        self.assertEqual(self.calls, [])
        self.assertIn("Unknown touch action", payload)


if __name__ == "__main__":
    unittest.main()
