"""Phase 10, item 10f — unit tests for ``profile_builder``
(``core/brain/teach.py``).

The builder is the one small addition this item allows: a
profile-parameterised builder next to ``live_chain()``. The
five proof tests drive it end to end; this file pins its
mechanics in isolation — phase order, dotted placeholders,
branching on a stored result, the N=3 stop rule as data, a
conditional halt, and a broken profile failing loudly.
"""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.brain.teach import live_chain, profile_builder  # noqa: E402


def _executor_ok(tool, args):
    return {"ok": True, "tool": tool, "args": args}


class TestProfileBuilderBasics(unittest.TestCase):
    def test_steps_run_in_order_and_end_cleanly(self):
        profile = {"id": "order", "phases": [
            {"name": "a", "step": {"tool": "write_file",
                                   "args": {"filepath": "/tmp/x"},
                                   "verify": {"kind": "ok"},
                                   "store_as": "a"},
             "next": "b"},
            {"name": "b", "step": {"tool": "write_file",
                                   "args": {"filepath": "/tmp/y"},
                                   "verify": {"kind": "ok"},
                                   "store_as": "b"},
             "next": None},
        ]}
        state = {}
        result = live_chain(profile_builder(profile), _executor_ok,
                            state, max_steps=10)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.steps_completed, 2)
        self.assertTrue(state["a"]["ok"] and state["b"]["ok"])

    def test_dotted_placeholder_substitutes_from_stored_result(self):
        seen = {}

        def executor(tool, args):
            seen.update(args)
            return {"ok": True}

        profile = {"id": "dots", "phases": [
            {"name": "decide", "step": {
                "read": "decide", "args": {},
                "verify": {"kind": "ok"}, "store_as": "decide"},
             "next": "act"},
            {"name": "act", "step": {
                "tool": "do_it", "args": {"key": "{decide.key}",
                                          "at": "{decide.at}"},
                "verify": {"kind": "ok"}, "store_as": "act"},
             "next": None},
        ]}
        state = {}
        reads = {"decide": lambda args: {"ok": True, "key": "jump",
                                         "at": 140}}
        result = live_chain(profile_builder(profile), executor, state,
                            reads=reads, max_steps=10)
        self.assertEqual(result.status, "completed")
        self.assertEqual(seen, {"key": "jump", "at": "140"})

    def test_unknown_placeholder_left_untouched(self):
        seen = {}

        def executor(tool, args):
            seen.update(args)
            return {"ok": True}

        profile = {"id": "braces", "phases": [
            {"name": "a", "step": {
                "tool": "write_file",
                "args": {"content": 'var d = {"x": 1}'},
                "verify": {"kind": "ok"}, "store_as": "a"},
             "next": None},
        ]}
        result = live_chain(profile_builder(profile), executor, {},
                            max_steps=10)
        self.assertEqual(result.status, "completed")
        self.assertEqual(seen["content"], 'var d = {"x": 1}')

    def test_branch_on_stored_field(self):
        for exit_code, expected_steps in ((0, 1), (1, 2)):
            profile = {"id": "branch", "phases": [
                {"name": "run", "step": {
                    "read": "judge", "args": {},
                    "verify": {"kind": "ok"}, "store_as": "judge"},
                 "next": {"field": "judge.exit", "equals": 0,
                          "then": "done", "else": "fix"}},
                {"name": "fix", "step": {
                    "tool": "write_file", "args": {},
                    "verify": {"kind": "ok"}, "store_as": "fix"},
                 "next": "done"},
                {"name": "done", "step": None},
            ]}
            state = {}
            reads = {"judge": lambda args, e=exit_code: {
                "ok": True, "exit": e}}
            result = live_chain(profile_builder(profile), _executor_ok,
                                state, reads=reads, max_steps=10)
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.steps_completed, expected_steps)

    def test_stop_rule_after_max_attempts(self):
        profile = {"id": "stop", "phases": [
            {"name": "run", "step": {
                "read": "judge", "args": {},
                "verify": {"kind": "ok"}, "store_as": "judge"},
             "next": {"field": "judge.exit", "equals": 0,
                      "then": "done", "else": "fix",
                      "max_attempts": 3, "attempt_key": "fix_attempts",
                      "give_up": "ask_user"}},
            {"name": "fix", "step": {
                "tool": "write_file", "args": {},
                "verify": {"kind": "ok"}, "store_as": "fix"},
             "next": "run"},
            {"name": "done", "step": None},
            {"name": "ask_user",
             "halt": "I tried 3 fixes and it is still failing."},
        ]}
        state = {}
        reads = {"judge": lambda args: {"ok": True, "exit": 1}}
        result = live_chain(profile_builder(profile), _executor_ok,
                            state, reads=reads, max_steps=50)
        self.assertEqual(result.status, "halted")
        self.assertEqual(state["fix_attempts"], 4)
        self.assertIn("3 fixes", result.reason)
        # 4 runs + 3 fixes = 7 steps; no 4th fix was built.
        self.assertEqual(result.steps_completed, 7)

    def test_halt_when_stops_with_named_reason(self):
        profile = {"id": "fell", "phases": [
            {"name": "observe", "step": {
                "read": "observe", "args": {},
                "verify": {"kind": "ok"}, "store_as": "observe"},
             "next": "check"},
            {"name": "check",
             "halt_when": {"field": "observe.fell", "equals": True,
                           "reason": "the player fell in the pit"},
             "step": {"tool": "write_file", "args": {},
                      "verify": {"kind": "ok"}, "store_as": "x"},
             "next": None},
        ]}
        reads = {"observe": lambda args: {"ok": True, "fell": True}}
        result = live_chain(profile_builder(profile), _executor_ok, {},
                            reads=reads, max_steps=10)
        self.assertEqual(result.status, "halted")
        self.assertIn("fell in the pit", result.reason)
        self.assertEqual(result.steps_completed, 1)

    def test_broken_profile_halts_loudly(self):
        profile = {"id": "broken", "phases": [
            {"name": "a", "step": {
                "tool": "write_file", "args": {},
                "verify": {"kind": "ok"}, "store_as": "a"},
             "next": "no_such_phase"},
        ]}
        result = live_chain(profile_builder(profile), _executor_ok, {},
                            max_steps=10)
        self.assertEqual(result.status, "halted")
        self.assertIn("no next phase", result.reason)

    def test_missing_branch_field_halts_instead_of_guessing(self):
        profile = {"id": "missing", "phases": [
            {"name": "a", "step": {
                "tool": "write_file", "args": {},
                "verify": {"kind": "ok"}, "store_as": "a"},
             "next": {"field": "a.nope", "equals": 0,
                      "then": "b", "else": "b"}},
            {"name": "b", "step": None},
        ]}
        result = live_chain(profile_builder(profile), _executor_ok, {},
                            max_steps=10)
        self.assertEqual(result.status, "halted")
        self.assertIn("did not report", result.reason)

    def test_profile_timing_log_records_per_phase_ms(self):
        profile = {"id": "timing", "phases": [
            {"name": "a", "step": {"tool": "write_file", "args": {},
                                   "verify": {"kind": "ok"},
                                   "store_as": "a"},
             "stage": "vyuk_ms", "next": "b"},
            {"name": "b", "step": {"tool": "write_file", "args": {},
                                   "verify": {"kind": "ok"},
                                   "store_as": "b"},
             "stage": "app_ms", "next": None},
        ]}
        state = {}
        result = live_chain(profile_builder(profile), _executor_ok,
                            state, max_steps=10)
        self.assertEqual(result.status, "completed")
        log = state["_profile_log"]
        self.assertEqual([e["step"] for e in log], ["a", "b"])
        self.assertEqual([e["stage"] for e in log],
                         ["vyuk_ms", "app_ms"])
        for entry in log:
            self.assertGreaterEqual(entry["ms"], 0.0)


if __name__ == "__main__":
    unittest.main()
