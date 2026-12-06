"""Wave 2 — safety + standing directive: the voice-path proofs.

Every test drives the real funnel (tools.execute), the way a voice
command does: no handler is called directly, no injectable is
passed at the funnel boundary. The only fakes are the seams the
production code already owns (the Phone Link driver, the practice
frame source, the capture guard / pre-flight) — the voice path
itself is real, including the confirm gate.

* W-83 (D-21-1, SAFETY): two codes arrive -> VYUK asks "Which
  sender?" WITHOUT speaking any digits; the chosen code is typed,
  never spoken.
* W-58 (B25): start a goal, say "Stop" mid-run -> the run halts
  and VYUK says what stopped. Speech stopping alone does not pass.
* W-85 (D-22-1): "Practise Genichiro" -> "I'm watching" AND a
  mark records a tell (not "I saw no change"); with no frame
  source, VYUK says so instead of claiming to watch.
"""

import asyncio
import json
import os
import tempfile
import time
import unittest

import numpy as np

import core.confirm_gate as confirm_gate
import core.failsafe as failsafe
import core.phase21_tools as p21
import core.phase22_tools as p22
from core.brain import goal_client_supply as supply
from core.brain import planner_rungoal as rg
from core.funnel import tools_gate
from core.funnel.tools_registry import tools
from core.memory.playbook_store import PlaybookStore


def _call(name, args, approve=False):
    """One funnel call, the way a voice command makes it."""
    confirm_gate.clear_handler()
    if approve:
        confirm_gate.register_handler(lambda n, s: True)
    try:
        return tools.execute(name, dict(args))
    finally:
        confirm_gate.clear_handler()


def _result(payload):
    assert payload.get("status") == "success", payload
    result = payload.get("result")
    return json.loads(result) if isinstance(result, str) else result


# ---------------------------------------------------------------------------
# W-83 — two-code 2FA ambiguity never speaks the digits
# ---------------------------------------------------------------------------

class _ChecksDriver:
    """Fake Phone Link driver: all preconditions pass."""

    def __init__(self, items, state="ok"):
        self._items = items
        self._state = state

    def app_present(self):
        return True, "installed"

    def phone_paired(self):
        return True, "paired"

    def bluetooth_on(self):
        return True, "on"

    def calls_permission_on(self):
        return True, "on"

    def messages_permission_on(self):
        return True, "on"

    def open_notifications(self):
        return True, "opened"

    def read_notifications(self):
        return {"state": self._state, "items": self._items,
                "detail": "%d item(s)" % len(self._items)}


def _msg(sender, body, app="Messages"):
    return {"app": app, "sender": sender, "body": body, "time": "now"}


class TwoCodeVoiceTests(unittest.TestCase):
    def setUp(self):
        self._saved = dict(p21._PHASE21_INJECT)

    def tearDown(self):
        p21._PHASE21_INJECT.clear()
        p21._PHASE21_INJECT.update(self._saved)

    def _run(self, items, **kw):
        p21._PHASE21_INJECT["driver"] = lambda: _ChecksDriver(items)
        payload = _call("read_signin_code",
                        dict(kw, approve=True), approve=True)
        return payload, _result(payload)

    def test_two_codes_names_senders_never_digits(self):
        payload, result = self._run(
            [_msg("GitHub", "Your code is 111111"),
             _msg("Google", "Your code is 222222")])
        self.assertFalse(result["ok"])
        # The ask names the senders, so the owner can choose.
        self.assertIn("GitHub", result["message"])
        self.assertIn("Google", result["message"])
        # SAFETY: neither code reaches any spoken field — or any
        # other field of the funnel payload at all.
        whole = json.dumps(payload)
        self.assertNotIn("111111", whole)
        self.assertNotIn("222222", whole)

    def test_same_sender_two_codes_never_speaks_digits(self):
        payload, result = self._run(
            [_msg("GitHub", "First code 111111, second code 222222")])
        self.assertFalse(result["ok"])
        self.assertIn("GitHub", result["message"])
        whole = json.dumps(payload)
        self.assertNotIn("111111", whole)
        self.assertNotIn("222222", whole)

    def test_single_code_stays_clean_through_funnel(self):
        payload, result = self._run(
            [_msg("GitHub", "Your GitHub code is 482913")],
            sender="GitHub")
        self.assertTrue(result["ok"])
        self.assertEqual(result["code"], "482913")
        # The spoken message never contains the digits; the code
        # exists only in the `code` field, for typing.
        self.assertNotIn("482913", result["message"])
        self.assertEqual(
            [k for k, v in result.items() if v == "482913"], ["code"])


# ---------------------------------------------------------------------------
# W-58 — stop a running goal
# ---------------------------------------------------------------------------

class StopGoalVoiceTests(unittest.TestCase):
    """The stop must not ask permission (confirm: NONE).

    The funnel's session-provenance lock gates every
    state-changing tool while provenance is "unknown" (the bare
    test-process state) — that overlay applies equally to
    stop_meeting / stop_companion, and is not this tool's own
    classification. So these tests run in the production
    user-session state (provenance "user", lock left ON): there
    a free tool must not ask, and no confirm handler is
    registered in any test below.
    """

    def setUp(self):
        self.assertFalse(failsafe.tripped(),
                         "failsafe already tripped before the test")
        self._orig_prov = tools_gate.session_provenance()
        tools_gate.set_session_provenance("user")

    def tearDown(self):
        confirm_gate.clear_handler()
        tools_gate.set_session_provenance(self._orig_prov)
        if failsafe.tripped():
            self.assertTrue(failsafe.reset(),
                            "failsafe would not re-arm after the test")

    def test_stop_names_the_goal_and_trips(self):
        payload = _call("stop_goal", {"goal": "book the flight"})
        result = _result(payload)
        self.assertTrue(result["ok"], result)
        self.assertIn("book the flight", result["message"])
        self.assertTrue(failsafe.tripped())
        # The signal the goal loop reads fires: the run halts at
        # its next step boundary.
        check = supply.stop_interruption_check()
        self.assertIsInstance(check, dict)
        self.assertFalse(check["resume"])

    def test_stop_needs_no_confirmation(self):
        # The canonical classifier says free (never asks
        # untainted), tier T1 — the same class as stop_meeting.
        from core.funnel.tool_classification import (
            classify_call, tool_tier)
        call = classify_call("stop_goal", {"goal": "book the flight"})
        self.assertFalse(call.needs_confirmation)
        self.assertEqual(tool_tier("stop_goal", {"goal": "x"})[0], "T1")
        # And the funnel agrees with no confirm handler at all.
        payload = tools.execute("stop_goal", {"goal": "book the flight"})
        result = _result(payload)
        self.assertTrue(result["ok"], result)
        self.assertTrue(failsafe.tripped())

    def test_run_halts_within_one_iteration(self):
        """A goal running, "Stop" mid-run -> the run halts.

        The picker trips the stop through the funnel on its first
        step (the voice "Stop"), then picks a harmless read. The
        run must end halted, and the picker must not be called a
        second time: the halt lands within one iteration, not
        after the run carries on. (The halt arrives via the run's
        own failsafe stop-check inside step 1 — "the failsafe is
        tripped (emergency stop)" — which fires before the picked
        step executes, so list_plans never runs.)
        """
        calls = []

        async def pick(goal, observation, history):
            calls.append(goal)
            if len(calls) == 1:
                stopped = _call("stop_goal",
                                {"goal": "open the calculator"})
                self.assertTrue(_result(stopped)["ok"], stopped)
            return {"tool": "list_plans", "args": {}}

        async def observe():
            return {"fg": "fake", "windows": ["fake"], "texts": []}

        def verify(expect_text, before, after, result_text):
            return ("met", "goal state observed")

        result = asyncio.run(rg.run_goal(
            "open the calculator", pick_action=pick, observe=observe,
            verify_expect=verify,
            interruption_check=supply.stop_interruption_check))
        self.assertIn("failsafe is tripped", result.lower(), result)
        self.assertEqual(len(calls), 1,
                         "the run carried on past the stop: %r" % result)


# ---------------------------------------------------------------------------
# W-85 — practice mode watches for real, or refuses honestly
# ---------------------------------------------------------------------------

def _alternating_source():
    """A frame source whose frames keep changing (a tell in motion).

    Alternates a light frame with the same frame carrying a dark
    patch (~2.7% of pixels), so consecutive frames always diff
    above the session's 2% change threshold.
    """
    state = {"flip": False}
    light = np.full((300, 400, 3), 240, dtype=np.uint8)
    dark = light.copy()
    dark[200:240, 200:280] = 0

    def source():
        state["flip"] = not state["flip"]
        return {"ok": True,
                "frame": dark if state["flip"] else light}

    return source


class PracticeWatchVoiceTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._dir.name, "playbooks.json")
        p22._PHASE22_INJECT["store"] = PlaybookStore(self.path)
        p22._PHASE22_INJECT["guard"] = lambda: None
        p22._PHASE22_INJECT["preflight"] = lambda title: (None, [])

    def tearDown(self):
        session = p22._PRACTICE_SESSION
        if session is not None and session.started:
            try:
                session.stop()
            except Exception:  # noqa: BLE001 — teardown never fails
                pass
        p22._PHASE22_INJECT.clear()
        p22._PRACTICE_SESSION = None
        self._dir.cleanup()

    def _start(self, **inject):
        p22._PHASE22_INJECT.update(inject)
        payload = _call("mastery_practice",
                        {"action": "start", "opponent": "Genichiro",
                         "app": "sekiro.exe"}, approve=True)
        return _result(payload)

    def test_start_watches_and_mark_records_a_tell(self):
        started = self._start(frame_source=_alternating_source())
        self.assertTrue(started["ok"], started)
        self.assertIn("I'm watching", started["message"])
        # The watch thread fills the ring from the live source;
        # a mark then records a tell — not "I saw no change".
        marked = None
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            payload = _call("mastery_practice",
                            {"action": "mark", "tell": "overhead"},
                            approve=True)
            marked = _result(payload)
            if marked.get("ok"):
                break
            time.sleep(0.1)
        self.assertTrue(marked and marked["ok"], marked)
        self.assertEqual(marked["tell"], "overhead")
        self.assertGreaterEqual(marked["repetitions"], 1)
        stopped = _result(_call(
            "mastery_practice", {"action": "stop"}, approve=True))
        self.assertTrue(stopped["ok"], stopped)
        self.assertIn("overhead", stopped["recorded"])

    def test_start_refuses_when_frames_never_come(self):
        def dead_source():
            return {"ok": False,
                    "reason": "no capture loop is running — "
                              "start one first"}

        started = self._start(frame_source=dead_source)
        self.assertFalse(started["ok"])
        # Honest refusal, never a false claim of watching.
        self.assertNotIn("I'm watching", started["message"])
        self.assertIn("can't watch", started["message"])

    def test_session_without_a_frame_source_refuses(self):
        # The start() refusal itself, at the seam: no frame
        # source at all means no watch thread and no "watching"
        # claim. (Through the funnel the handler always supplies
        # the production source, so this path is unit-level.)
        session = p22.PracticeSession(
            "sekiro.exe", "Genichiro", store=PlaybookStore(self.path),
            frame_source=None, guard=lambda: None,
            preflight=lambda title: (None, []))
        started = session.start()
        self.assertFalse(started["ok"])
        self.assertFalse(session.started)
        self.assertIn("can't watch", started["reason"])


if __name__ == "__main__":
    unittest.main()
