"""Regression tests for the Tier 1 debug-sweep fixes.

Covers the areas Tier 1 found with zero direct coverage
(checkpoint gates, planner_goalhelpers control gate,
groq_vision_payload, send_image_frame fallback status) plus
the confirmation gate (B1) and the mixed-fraction normaliser
(C-B11). Each test pins the fixed behaviour, not the old one.
"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.brain import checkpoint as ck
from core.brain import planner_goalhelpers as gh
from core.brain.spoken_maths import normalise_spoken
from core.brain.turn_machine_input import accepts_confirmation
from core.voice.cloud_text_helpers import groq_vision_payload


def _run(plan, budget=50):
    tmp = tempfile.TemporaryDirectory()
    store = ck.CheckpointStore(tmp.name)
    ran = []

    def execute(step):
        ran.append(step["tool"])
        return {"ok": True, "result": "done", "legs": [step["tool"]]}

    run = ck.CheckpointRun("r1", plan, execute, store, epoch="e1",
                           step_budget=budget)
    return run, ran, store, tmp


class CheckpointGateTests(unittest.TestCase):
    def test_denied_step_never_reexecutes_after_resume(self):
        # A-B2a: records [a done, b denied, c done] with the run
        # left budget-exhausted; a fresh resume must not re-run b.
        plan = [{"tool": "a"}, {"tool": "b", "confirm": True},
                {"tool": "c"}, {"tool": "d"}]
        run, ran, store, tmp = _run(plan, budget=2)
        self.assertEqual(run.run(), {"state": "paused", "step_index": 1})
        self.assertEqual(run.resume("deny", "e1"),
                         {"state": "budget_exhausted", "step_index": 3})
        self.assertEqual(ran, ["a", "c"])
        run2, ran2, _store2, tmp2 = _run(plan, budget=99)
        run2.store = store
        self.assertEqual(run2.run(resume=True),
                         {"state": "budget_exhausted", "step_index": 3})
        self.assertEqual(ran2, [])

    def test_later_confirm_pauses_after_deny(self):
        # A-B2b: one approval must not cover later gated steps.
        plan = [{"tool": "a", "confirm": True}, {"tool": "b"},
                {"tool": "c", "confirm": True}, {"tool": "d"}]
        run, ran, store, tmp = _run(plan)
        self.assertEqual(run.run(), {"state": "paused", "step_index": 0})
        self.assertEqual(run.resume("deny", "e1"),
                         {"state": "paused", "step_index": 2})
        self.assertEqual(ran, ["b"])
        self.assertEqual(run.resume("approve", "e1"),
                         {"state": "complete", "steps": 4})
        self.assertEqual(ran, ["b", "c", "d"])

    def test_later_confirm_pauses_after_approve(self):
        plan = [{"tool": "a", "confirm": True}, {"tool": "b"},
                {"tool": "c", "confirm": True}, {"tool": "d"}]
        run, ran, store, tmp = _run(plan)
        run.run()
        self.assertEqual(run.resume("approve", "e1"),
                         {"state": "paused", "step_index": 2})
        self.assertEqual(ran, ["a", "b"])
        self.assertEqual(run.resume("approve", "e1"),
                         {"state": "complete", "steps": 4})
        self.assertEqual(ran, ["a", "b", "c", "d"])

    def test_resume_restores_budgets_not_fresh_allowance(self):
        # A-B2c: a fresh object resuming must honour the
        # checkpoint's remaining budget, not its own default.
        plan = [{"tool": "a", "confirm": True}, {"tool": "b"},
                {"tool": "c"}, {"tool": "d"}]
        run, ran, store, tmp = _run(plan, budget=2)
        run.run()
        run.resume("deny", "e1")
        run2, ran2, _s, tmp2 = _run(plan, budget=99)
        run2.store = store
        self.assertEqual(run2.run(resume=True),
                         {"state": "budget_exhausted", "step_index": 3})
        self.assertEqual(ran2, [])


class ConfirmationGateTests(unittest.TestCase):
    def test_bare_do_it_never_confirms_irreversible(self):
        # A-B1: "yes, do it" / "yes, go ahead" are bare
        # affirmations, not restatements.
        for utterance in ("yes, do it", "yes, go ahead", "do it",
                          "go ahead", "yes", "yeah"):
            self.assertFalse(accepts_confirmation(utterance, "delete"),
                             utterance)

    def test_restatement_still_confirms(self):
        self.assertTrue(accepts_confirmation("yes, delete it", "delete"))
        self.assertTrue(accepts_confirmation(
            "yes, go ahead and delete the file", "delete"))
        self.assertTrue(accepts_confirmation(
            "yes, send the email", "send_email"))

    def test_plain_actions_unchanged(self):
        self.assertTrue(accepts_confirmation("yes, do it", "open"))
        self.assertTrue(accepts_confirmation("sure", "open"))
        self.assertFalse(accepts_confirmation("no", "delete"))


class ControlGateTests(unittest.TestCase):
    def test_coords_only_click_by_mark_refused(self):
        # C-B3: click_by_mark is a name-addressed control tool;
        # coordinates-only must be refused like the other two.
        ok, reason, _note = gh._control_gate(
            "click_by_mark", {"x": 100, "y": 200}, None)
        self.assertFalse(ok)
        self.assertIn("coordinates-only", reason)

    def test_mark_click_with_mark_passes(self):
        ok, _reason, _note = gh._control_gate(
            "click_by_mark", {"mark_id": "m3"}, None)
        self.assertTrue(ok)

    def test_non_control_tool_passes(self):
        ok, _reason, _note = gh._control_gate(
            "write_file", {"path": "x"}, None)
        self.assertTrue(ok)


class VisionPayloadTests(unittest.TestCase):
    def test_tool_and_tool_calls_messages_skipped(self):
        # D-B1: bare role:"tool" messages (orphans without their
        # tool_call_id, or with one whose assistant call was
        # dropped) are rejected by the API with 400.
        history = [
            {"role": "user", "content": "what is on screen?"},
            {"role": "assistant", "content": None,
             "tool_calls": [{"id": "c1", "function": {
                 "name": "read_file", "arguments": "{}"}}]},
            {"role": "tool", "content": "file contents",
             "tool_call_id": "c1"},
            {"role": "assistant", "content": "the file says hello"},
            {"role": "tool", "content": "orphan, no id"},
        ]
        payload = groq_vision_payload(b"\x00\x01", "image/jpeg",
                                      "describe", history=history)
        roles = [(m["role"], m.get("content"))
                 for m in payload["messages"]]
        self.assertNotIn("tool", [m["role"] for m in payload["messages"]])
        self.assertFalse(any(m.get("tool_calls")
                             for m in payload["messages"]))
        self.assertIn(("assistant", "the file says hello"), roles)
        self.assertIn(("user", "what is on screen?"), roles)


class SendImageFrameTests(unittest.TestCase):
    def _session(self, brain_turn_result):
        from core.voice.cloud_text_client import GroqSession

        session = GroqSession()
        session.is_connected = True

        async def _vision_fail(*_args, **_kwargs):
            return False

        async def _brain_turn(_text):
            return brain_turn_result

        session._vision_turn = _vision_fail
        session._brain_turn = _brain_turn
        session._last_user_question = lambda: "what is this?"
        return session

    def test_failed_fallback_turn_reports_failed_not_degraded(self):
        # D-B2: when the OCR fallback turn itself delivers
        # nothing, the status is "failed", never "degraded".
        from core.voice import local_client

        session = self._session(False)
        with mock.patch.object(
                local_client.LocalLiveSession, "_describe_frame",
                staticmethod(lambda _b: "ocr text")):
            status = asyncio.run(
                session.send_image_frame(b"\x00\x01", "image/jpeg", "q"))
        self.assertEqual(status, "failed")

    def test_successful_fallback_turn_reports_degraded(self):
        from core.voice import local_client

        session = self._session(True)
        with mock.patch.object(
                local_client.LocalLiveSession, "_describe_frame",
                staticmethod(lambda _b: "ocr text")):
            status = asyncio.run(
                session.send_image_frame(b"\x00\x01", "image/jpeg", "q"))
        self.assertEqual(status, "degraded")


class MixedFractionTests(unittest.TestCase):
    def test_digit_word_fraction_normalises(self):
        # C-B11: "7 over three" is a natural ASR shape.
        self.assertEqual(normalise_spoken("7 over three"), "7/3")
        self.assertEqual(normalise_spoken("seven over 3"), "7/3")
        self.assertEqual(normalise_spoken("7 over 3"), "7/3")
        self.assertEqual(normalise_spoken("7 divided by three"), "7/3")
        self.assertEqual(normalise_spoken("minus 7 over three"), "-7/3")

    def test_mixed_fraction_rejects_ambiguity(self):
        self.assertIsNone(normalise_spoken("7 over zero"))
        self.assertIsNone(
            normalise_spoken("7 over three and 2 over five"))

    def test_pure_word_fraction_unchanged(self):
        self.assertEqual(normalise_spoken("seven over three"), "7/3")
        self.assertEqual(normalise_spoken("7/3"), "7/3")


if __name__ == "__main__":
    unittest.main()
