"""Shipped unit tests — Phase 18 section 3 (risk ladder).

Covers the ladder's moving parts headlessly (real Windows
field-check stays owed, as for every Phase 18 item):
* the hearing flag (hearing_from_segments thresholds, the
  hearing_turn contextvar, the gate's T1 elevation);
* the tier column (tool_tier / tool_tier_static /
  risk_compensation / tier_destination, incl. the T3
  per-action overrides and the T4 money-guard leg);
* the confirm summary (tier prefix, hearing note, the T3
  destination refusal with authority "risk-ladder");
* the _tool_tier promotion (the general column as fallback,
  the paste_text tightening, the COV02 egress overlay);
* the journal compensation hook (T2/T3 executions carry the
  reversibility sentence; T0/T1 do not);
* the _transcribe hearing wiring (segment confidences reach
  self._last_hearing; the lite utterance turn carries the
  flag into _respond).

Stdlib unittest only. Run via tests/run_tests.py.
"""

from __future__ import annotations

import asyncio
import pathlib
import tempfile
import unittest

try:
    from _activity_guard import ActivityLogGuard
except ImportError:  # run as a package module instead of top-level
    from tests._activity_guard import ActivityLogGuard  # type: ignore

try:
    from core import confirm_gate
    from core import injection
    from core.config import config as app_config
    from core.funnel import tool_classification as tc
    from core.funnel import tools_gate as gate
    from core.funnel import tools_gate_tier as tier_mod
    from core.hearing import hearing, hearing_turn
    from core.voice.mouth_transcript_wer import hearing_from_segments
except Exception as exc:  # noqa: BLE001 — missing dep: skip, not error
    raise unittest.SkipTest(f"risk ladder unavailable: {exc}")

_PACKAGE_ROOT = pathlib.Path(__file__).resolve().parent.parent

nc = gate._needs_confirmation


def _clear_gate_state():
    injection.clear_taint(force=True)
    tc._foreground_is_shell = lambda: False
    app_config.speaker_lock = False
    gate.set_session_provenance("user")


class HearingTests(unittest.TestCase):
    def test_hearing_from_segments_thresholds(self):
        clear = [{"avg_logprob": -0.2, "no_speech_prob": 0.1}]
        self.assertEqual(hearing_from_segments(clear), "clear")
        self.assertEqual(hearing_from_segments([]), "uncertain")
        self.assertEqual(
            hearing_from_segments(
                [{"avg_logprob": -1.5, "no_speech_prob": 0.1}]),
            "uncertain")
        self.assertEqual(
            hearing_from_segments(
                [{"avg_logprob": -0.2, "no_speech_prob": 0.7}]),
            "uncertain")
        # One bad segment of two is uncertain (ANY segment).
        self.assertEqual(
            hearing_from_segments(clear + [
                {"avg_logprob": -2.0, "no_speech_prob": 0.1}]),
            "uncertain")
        # No confidence data at all is uncertain, not clear.
        self.assertEqual(
            hearing_from_segments([{"text": "hello"}]), "uncertain")
        # The boundary itself is clear (strictly below / above).
        self.assertEqual(
            hearing_from_segments(
                [{"avg_logprob": -1.0, "no_speech_prob": 0.6}]),
            "clear")

    def test_hearing_turn_contextvar(self):
        self.assertEqual(hearing(), "not-a-voice-turn")
        with hearing_turn("clear"):
            self.assertEqual(hearing(), "clear")
            with hearing_turn("uncertain"):
                self.assertEqual(hearing(), "uncertain")
            self.assertEqual(hearing(), "clear")
        self.assertEqual(hearing(), "not-a-voice-turn")
        # An unknown state reads as uncertain (fail-closed),
        # never as clear.
        with hearing_turn("bogus"):
            self.assertEqual(hearing(), "uncertain")
        with hearing_turn(""):
            self.assertEqual(hearing(), "uncertain")


class ToolTierTests(unittest.TestCase):
    def test_static_tiers_spot_checks(self):
        self.assertEqual(tc.tool_tier_static("send_email")[0], "T3")
        self.assertEqual(tc.tool_tier_static("write_file")[0], "T2")
        self.assertEqual(tc.tool_tier_static("battery_health")[0], "T0")
        self.assertEqual(tc.tool_tier_static("type_text")[0], "T1")
        self.assertEqual(tc.tool_tier_static("no_such_tool")[0], "T2")

    def test_per_call_tiers_spot_checks(self):
        self.assertEqual(
            tc.tool_tier("invoice", {"action": "send"})[0], "T3")
        self.assertEqual(
            tc.tool_tier("invoice", {"action": "render"})[0], "T1")
        self.assertEqual(
            tc.tool_tier("voice_agent", {"action": "call"})[0], "T3")
        self.assertEqual(
            tc.tool_tier("voice_agent", {"action": "agent"})[0], "T1")
        self.assertEqual(
            tc.tool_tier("voice_agent", {"action": "serve"})[0], "T3")
        self.assertEqual(
            tc.tool_tier("translations", {"action": "translate"})[0],
            "T3")
        self.assertEqual(
            tc.tool_tier("translations", {"action": "project"})[0],
            "T1")
        self.assertEqual(
            tc.tool_tier("billing",
                         {"action": "customer", "mode": "create"})[0],
            "T3")
        self.assertEqual(
            tc.tool_tier("billing", {"action": "status"})[0], "T0")
        self.assertEqual(tc.tool_tier("take_screenshot", {})[0], "T0")
        self.assertEqual(
            tc.tool_tier("take_screenshot",
                         {"save_path": "/tmp/x.png"})[0], "T2")
        self.assertEqual(
            tc.tool_tier("browser_control", {"action": "goto"})[0],
            "T1")
        self.assertEqual(
            tc.tool_tier("browser_control",
                         {"action": "close_tab"})[0], "T2")
        self.assertEqual(
            tc.tool_tier("click_anywhere",
                         {"action_class": "navigation"})[0], "T1")
        self.assertEqual(tc.tool_tier("click_anywhere", {})[0], "T2")
        self.assertEqual(
            tc.tool_tier("run_command", {"action": "poll"})[0], "T0")
        self.assertEqual(tc.tool_tier("run_command", {})[0], "T2")
        self.assertEqual(
            tc.tool_tier("type_text", {"text": "hi"})[0], "T1")
        self.assertEqual(tc.tool_tier("paste_text", {})[0], "T2")

    def test_money_guard_leg_is_t4(self):
        # An OTP-shaped arg is refused by the money guard, so the
        # call tiers T4 — never asked, never executed.
        self.assertEqual(
            tc.tool_tier("type_text",
                         {"text": "my OTP is 123456"})[0], "T4")

    def test_risk_compensation(self):
        comps, manual = tc.risk_compensation("send_email", {}, "T3")
        self.assertEqual(comps, [])
        self.assertEqual(len(manual), 1)
        self.assertIn("can't be unsent", manual[0])
        comps, manual = tc.risk_compensation(
            "file_control", {"action": "delete"}, "T2")
        self.assertEqual(comps, [])
        self.assertIn("Recycle Bin", manual[0])
        comps, manual = tc.risk_compensation("write_file", {}, "T2")
        self.assertEqual(comps, [])
        self.assertIn("No automatic undo", manual[0])
        self.assertEqual(tc.risk_compensation("battery_health", {},
                                              "T0"), ([], []))

    def test_tier_destination(self):
        self.assertEqual(
            tc.tier_destination("send_email", {"to": "a@b.c"}),
            "a@b.c")
        self.assertEqual(
            tc.tier_destination(
                "voice_agent", {"action": "call", "number": "+91 1"}),
            "+91 1")
        self.assertEqual(
            tc.tier_destination(
                "wake_on_lan", {"mac": "AA:BB:CC:DD:EE:FF"}),
            "AA:BB:CC:DD:EE:FF")
        self.assertEqual(
            tc.tier_destination(
                "agent_call", {"action": "call", "agent": "bot"}),
            "bot")
        self.assertEqual(
            tc.tier_destination(
                "create_calendar_event", {"title": "Dentist"}),
            "your calendar")
        self.assertEqual(
            tc.tier_destination("billing", {"action": "customer"}),
            "Stripe (test mode)")
        self.assertIsNone(
            tc.tier_destination("send_email", {"subject": "hi"}))
        self.assertIsNone(
            tc.tier_destination("agent_call", {"action": "call"}))


class HearingGateTests(unittest.TestCase):
    def setUp(self):
        self._guard = ActivityLogGuard(_PACKAGE_ROOT)
        self._guard.__enter__()
        self._orig_fg = tc._foreground_is_shell
        self._orig_lock = getattr(app_config, "speaker_lock", False)
        self._orig_prov = gate.session_provenance()
        _clear_gate_state()

    def tearDown(self):
        tc._foreground_is_shell = self._orig_fg
        app_config.speaker_lock = self._orig_lock
        gate.set_session_provenance(self._orig_prov)
        injection.clear_taint()
        self._guard.__exit__(None, None, None)

    def test_t1_elevates_on_uncertain_hearing_only(self):
        # T1 is free on a clear turn and on a typed turn (the
        # default "not-a-voice-turn"), and asks on uncertain.
        self.assertFalse(nc("type_text", {"text": "hi"}))
        with hearing_turn("clear"):
            self.assertFalse(nc("type_text", {"text": "hi"}))
        with hearing_turn("uncertain"):
            self.assertTrue(nc("type_text", {"text": "hi"}))
        self.assertFalse(nc("type_text", {"text": "hi"}))

    def test_t0_stays_free_on_uncertain_hearing(self):
        with hearing_turn("uncertain"):
            self.assertFalse(nc("battery_health", {}))
            # A read leg of a gated tool is T0 too.
            self.assertFalse(nc("billing", {"action": "status"}))

    def test_t2_already_asks_whatever_the_hearing(self):
        with hearing_turn("clear"):
            self.assertTrue(nc("write_file", {"path": "/tmp/x"}))
        with hearing_turn("uncertain"):
            self.assertTrue(nc("write_file", {"path": "/tmp/x"}))

    def test_navigation_t1_elevates(self):
        with hearing_turn("uncertain"):
            self.assertTrue(
                nc("browser_control", {"action": "goto"}))
            self.assertTrue(
                nc("click_anywhere", {"action_class": "navigation"}))


class ConfirmSummaryTests(unittest.TestCase):
    def setUp(self):
        self._guard = ActivityLogGuard(_PACKAGE_ROOT)
        self._guard.__enter__()
        self._seen = []
        self._orig_handler = None
        try:
            self._orig_handler = confirm_gate._handler
        except Exception:  # noqa: BLE001 — no handler stored
            pass

        def _handler(tool, summary, *args):
            self._seen.append((tool, summary))
            return True

        confirm_gate.register_handler(_handler)

    def tearDown(self):
        confirm_gate.clear_handler()
        if self._orig_handler is not None:
            try:
                confirm_gate.register_handler(self._orig_handler)
            except Exception:  # noqa: BLE001 — best effort
                pass
        self._guard.__exit__(None, None, None)

    def test_t2_summary_names_tier_and_reversibility(self):
        self.assertTrue(confirm_gate.request_confirmation(
            "write_file", {"path": "/tmp/x.txt"}))
        tool, summary = self._seen[-1]
        self.assertEqual(tool, "write_file")
        self.assertTrue(summary.startswith("Tier 2 — "),
                        summary)
        self.assertIn("No automatic undo", summary)
        self.assertIn("path=/tmp/x.txt", summary)

    def test_t3_summary_names_destination_and_unsendable(self):
        self.assertTrue(confirm_gate.request_confirmation(
            "send_email", {"to": "a@b.c", "subject": "hi"}))
        tool, summary = self._seen[-1]
        self.assertTrue(summary.startswith("Tier 3 — "), summary)
        self.assertIn("can't be unsent", summary)
        self.assertIn("to=a@b.c", summary)

    def test_t3_without_destination_is_refused(self):
        before = len(self._seen)
        self.assertFalse(confirm_gate.request_confirmation(
            "send_email", {"subject": "hi"}))
        # The handler was never invoked: no popup, no approval.
        self.assertEqual(len(self._seen), before)
        decision = confirm_gate.last_decision()
        self.assertIsNotNone(decision)
        self.assertEqual(decision["authority"], "risk-ladder")
        self.assertFalse(decision["approved"])
        self.assertEqual(decision["tool_name"], "send_email")

    def test_t3_inherent_destinations_ask(self):
        self.assertTrue(confirm_gate.request_confirmation(
            "create_calendar_event",
            {"title": "Dentist", "start": "tomorrow 10:00"}))
        self.assertTrue(confirm_gate.request_confirmation(
            "agent_call",
            {"action": "call", "agent": "weather-bot",
             "text": "hi"}))
        self.assertFalse(confirm_gate.request_confirmation(
            "agent_call", {"action": "call", "text": "hi"}))
        self.assertFalse(confirm_gate.request_confirmation(
            "wake_on_lan", {"broadcast": "255.255.255.255"}))
        self.assertTrue(confirm_gate.request_confirmation(
            "wake_on_lan", {"mac": "AA:BB:CC:DD:EE:FF"}))

    def test_hearing_note_on_uncertain_turn(self):
        with hearing_turn("uncertain"):
            self.assertTrue(confirm_gate.request_confirmation(
                "type_text", {"text": "hello"}))
            self.assertTrue(
                self._seen[-1][1].startswith(
                    "I didn't hear that clearly — "), self._seen[-1][1])
            self.assertTrue(confirm_gate.request_confirmation(
                "write_file", {"path": "/tmp/y.txt"}))
            self.assertIn("I didn't hear that clearly — ",
                          self._seen[-1][1])
            self.assertIn("Tier 2 — ", self._seen[-1][1])
        self.assertTrue(confirm_gate.request_confirmation(
            "type_text", {"text": "hello"}))
        self.assertFalse(
            self._seen[-1][1].startswith(
                "I didn't hear that clearly — "))


class ToolTierPromotionTests(unittest.TestCase):
    def setUp(self):
        # Two seams: _tool_tier reads tools_gate_tier's own
        # _foreground_is_shell import, while the general
        # column reads tool_classification's.
        self._orig_fg = tc._foreground_is_shell
        self._orig_fg_tier = tier_mod._foreground_is_shell
        tc._foreground_is_shell = lambda: False
        tier_mod._foreground_is_shell = lambda: False

    def tearDown(self):
        tc._foreground_is_shell = self._orig_fg
        tier_mod._foreground_is_shell = self._orig_fg_tier

    def test_paste_family_is_tier_2_outside_a_shell(self):
        # D-RISK-4: a T2 tool never tiers 1 under soft taint
        # because a scope is active — the old type-family branch
        # returned 1 for these outside a shell.
        for name in ("paste_text", "type_clipboard", "paste_snippet"):
            with self.subTest(tool=name):
                self.assertEqual(tier_mod._tool_tier(name, {}), 2)

    def test_type_text_still_tiers_by_shell(self):
        self.assertEqual(tier_mod._tool_tier(
            "type_text", {"text": "hi"}), 1)
        tc._foreground_is_shell = lambda: True
        tier_mod._foreground_is_shell = lambda: True
        self.assertEqual(tier_mod._tool_tier(
            "type_text", {"text": "hi"}), 2)

    def test_effectful_reads_stay_tier_2(self):
        # COV02_FIVE, via the egress overlay: list_app_updates
        # joined _EGRESS_TOOLS in this change.
        for name in ("list_app_updates", "ping_host", "ssl_cert_info",
                     "trace_route"):
            with self.subTest(tool=name):
                self.assertEqual(tier_mod._tool_tier(name, {}), 2)
        self.assertEqual(tier_mod._tool_tier("browser_read", {}), 0)

    def test_general_column_fallback(self):
        # A T2 tool the branches never name tiers 2 via the
        # column; a free navigation call tiers 1; a read tiers 0.
        self.assertEqual(tier_mod._tool_tier("write_file", {}), 2)
        self.assertEqual(tier_mod._tool_tier(
            "browser_control", {"action": "goto"}), 1)
        self.assertEqual(tier_mod._tool_tier(
            "browser_control", {"action": "close_tab"}), 2)
        self.assertEqual(
            tier_mod._tool_tier("battery_health", {}), 0)
        # The launch overlay survives the promotion (C1 brief).
        self.assertEqual(
            tier_mod._tool_tier(
                "launch_application", {"app_name": "notepad"}), 2)


class JournalCompensationTests(unittest.TestCase):
    def setUp(self):
        self._guard = ActivityLogGuard(_PACKAGE_ROOT)
        self._guard.__enter__()
        self._tmp = tempfile.TemporaryDirectory()
        from core import tool_receipts as receipts
        from core.funnel import tool_operations as ops

        self._receipts = receipts
        self._store = receipts.install_store(
            pathlib.Path(self._tmp.name) / "receipts.jsonl")
        receipts.reset_receipt_degraded()
        ops.set_store({})
        self._orig_log = confirm_gate._log_decision
        confirm_gate._log_decision = lambda *a, **k: None
        confirm_gate.clear_handler()
        confirm_gate.register_handler(lambda *a, **k: True)
        from core.funnel import tools_registry as registry_mod

        self._reg = registry_mod.ToolRegistry()
        self._reg.register(
            "f18_probe_write", "probe",
            {"type": "object", "properties": {"path": {"type": "string"}}},
            lambda **kw: {"ok": True})

    def tearDown(self):
        confirm_gate._log_decision = self._orig_log
        confirm_gate.clear_handler()
        from core import tool_receipts as receipts

        receipts.reset_default()
        self._tmp.cleanup()
        self._guard.__exit__(None, None, None)

    def test_t2_execution_carries_the_reversibility_sentence(self):
        from core.desktop import action_journal as journal

        self._reg.execute("write_file",
                          {"path": "/tmp/x.txt", "content": "hi"})
        entries = journal.load_entries(self._store)
        self.assertEqual(len(entries), 1)
        plan = journal.compensation_plan(entries[0])
        self.assertEqual(plan["status"], "no_undo_available")
        self.assertEqual(plan["manual_steps"], [
            "No automatic undo exists for this action yet — "
            "inspect what it changed and reverse it by hand."])

    def test_t3_execution_carries_the_unsendable_sentence(self):
        from core.desktop import action_journal as journal

        self._reg.execute("send_email",
                          {"to": "a@b.c", "subject": "hi",
                           "body": "hello"})
        entries = journal.load_entries(self._store)
        self.assertEqual(len(entries), 1)
        plan = journal.compensation_plan(entries[0])
        self.assertIn("can't be unsent", plan["manual_steps"][0])

    def test_t0_t1_executions_carry_no_tier_sentence(self):
        from core.desktop import action_journal as journal

        self._reg.execute("mouse_control", {"x": 1, "y": 2})
        self._reg.execute("battery_health", {})
        entries = journal.load_entries(self._store)
        self.assertEqual(len(entries), 2)
        for entry in entries:
            plan = journal.compensation_plan(entry)
            # No tier sentence recorded: the plan falls back to
            # the journal's generic inspect-by-hand step.
            self.assertTrue(
                plan["manual_steps"][0].startswith("Inspect what "),
                plan["manual_steps"])


class TranscribeHearingTests(unittest.TestCase):
    def _canned_words(self, segments):
        return {"engine": "faster-whisper", "text": "open notepad",
                "segments": segments, "language": "en",
                "model_arg": "tiny", "elapsed_s": 0.01, "error": None}

    def test_local_transcribe_records_hearing(self):
        from core.voice import asr as asr_mod
        from core.voice import local_client_mic as mic_mod

        session = mic_mod.LocalLiveSessionMicMixin()
        session._ensure_whisper = lambda: True
        orig = asr_mod.transcribe_with_words
        asr_mod.transcribe_with_words = lambda *a, **k: self._canned_words(
            [{"text": "open notepad", "avg_logprob": -0.2,
              "no_speech_prob": 0.1}])
        try:
            text = session._transcribe(b"\x00\x00" * 1600)
        finally:
            asr_mod.transcribe_with_words = orig
        self.assertEqual(text, "open notepad")
        self.assertEqual(session._last_hearing, "clear")

    def test_local_transcribe_uncertain_on_low_confidence(self):
        from core.voice import asr as asr_mod
        from core.voice import local_client_mic as mic_mod

        session = mic_mod.LocalLiveSessionMicMixin()
        session._ensure_whisper = lambda: True
        orig = asr_mod.transcribe_with_words
        asr_mod.transcribe_with_words = lambda *a, **k: self._canned_words(
            [{"text": "open notepad", "avg_logprob": -2.0,
              "no_speech_prob": 0.1}])
        try:
            text = session._transcribe(b"\x00\x00" * 1600)
        finally:
            asr_mod.transcribe_with_words = orig
        self.assertEqual(text, "open notepad")
        self.assertEqual(session._last_hearing, "uncertain")

    def test_local_transcribe_failed_is_uncertain(self):
        from core.voice import local_client_mic as mic_mod

        session = mic_mod.LocalLiveSessionMicMixin()
        session._ensure_whisper = lambda: False
        self.assertEqual(session._transcribe(b"\x00\x00" * 1600), "")
        self.assertEqual(session._last_hearing, "uncertain")

    def test_lite_transcribe_records_hearing(self):
        from core.voice import asr as asr_mod
        from core.voice import lite_client_session as lite_mod

        session = lite_mod.LiteLiveSession()
        session._ensure_whisper = lambda: True
        orig = asr_mod.transcribe_with_words
        asr_mod.transcribe_with_words = lambda *a, **k: self._canned_words(
            [{"text": "open notepad", "avg_logprob": -0.2,
              "no_speech_prob": 0.1}])
        try:
            text = session._transcribe(b"\x00\x00" * 1600)
        finally:
            asr_mod.transcribe_with_words = orig
        self.assertEqual(text, "open notepad")
        self.assertEqual(session._last_hearing, "clear")

    def test_cloud_transcribe_propagates_helper_hearing(self):
        from core.voice import cloud_text_lifecycle as cloud_mod

        session = cloud_mod.GroqSessionLifecycleMixin()

        class _Helper:
            _last_hearing = "uncertain"

            def _transcribe(self, pcm_bytes):
                return "open notepad"

        session._speech_helper = _Helper()
        self.assertEqual(session._transcribe(b"\x00\x00" * 1600),
                         "open notepad")
        self.assertEqual(session._last_hearing, "uncertain")


class LiteTurnHearingTests(unittest.IsolatedAsyncioTestCase):
    async def test_utterance_turn_carries_hearing_into_respond(self):
        from core.voice import lite_client_session as lite_mod
        from core.voice import live_latency as latency_mod
        from core.voice import local_client as local_mod

        session = lite_mod.LiteLiveSession()
        heard = {}

        async def _fake_respond(text):
            heard["hearing"] = hearing()
            heard["text"] = text

        session._respond = _fake_respond

        def _fake_transcribe(pcm):
            session._last_hearing = "uncertain"
            return "open notepad"

        session._transcribe = _fake_transcribe
        orig_consult = lite_mod._consult_turn_detector
        orig_hall = local_mod._is_probable_hallucination
        orig_finish = latency_mod.finish_turn_timer
        orig_emit = lite_mod.LiteLiveSession._emit_user
        lite_mod._consult_turn_detector = lambda *a, **k: None
        local_mod._is_probable_hallucination = lambda *a, **k: False
        latency_mod.finish_turn_timer = lambda *a, **k: None
        lite_mod.LiteLiveSession._emit_user = lambda self, text: None
        try:
            await session._process_utterance_turn(b"\x10\x04" * 1600,
                                                  0.0)
        finally:
            lite_mod._consult_turn_detector = orig_consult
            local_mod._is_probable_hallucination = orig_hall
            latency_mod.finish_turn_timer = orig_finish
            lite_mod.LiteLiveSession._emit_user = orig_emit
        self.assertEqual(heard.get("hearing"), "uncertain")
        self.assertEqual(heard.get("text"), "open notepad")
        # The flag does not leak past the turn.
        self.assertEqual(hearing(), "not-a-voice-turn")


if __name__ == "__main__":
    unittest.main()
