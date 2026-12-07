"""Phase 17.4 — the offline brain: measure first, then harden.

M2 tool-call hardening (local_client_toolparse + the builtin
pre-dispatch check), the M1 VYUK-turns race battery
(think_bakeoff), the M3 router null result (D-OFFLINE-7), and the
M4 playbook bridge headless proof. Linux numbers only: no local
model and no cloud engine exist on this box, so every live
measurement is honestly NO-DATA until the field check.
"""

import json
import unittest

from core.voice.local_client_toolparse import (
    measure_tool_call_validity,
    repair_text_for_reply,
    validate_tool_call,
)


class TestValidateToolCall(unittest.TestCase):
    def test_valid_call(self):
        verdict = validate_tool_call("get_current_time_date", {})
        self.assertTrue(verdict["valid"])
        self.assertEqual(verdict["reason"], "ok")
        self.assertIsNone(verdict["problem"])

    def test_invented_tool_with_hints(self):
        verdict = validate_tool_call("store_memory", {})
        self.assertFalse(verdict["valid"])
        self.assertEqual(verdict["reason"], "invented-tool")
        self.assertIn("Unknown tool: store_memory", verdict["problem"])
        # The closest-hint repair names a real memory tool.
        self.assertIn("recall_memories", verdict["hints"])
        self.assertIn("Did you mean", verdict["hints"])

    def test_missing_required_arg(self):
        verdict = validate_tool_call("set_volume_level", {})
        self.assertFalse(verdict["valid"])
        self.assertEqual(verdict["reason"], "invalid-args")
        self.assertIn("percent", verdict["problem"])
        self.assertIn("required", verdict["problem"])

    def test_wrong_type_arg(self):
        verdict = validate_tool_call(
            "set_volume_level", {"percent": "loud"})
        self.assertFalse(verdict["valid"])
        self.assertEqual(verdict["reason"], "invalid-args")
        self.assertIn("percent", verdict["problem"])

    def test_undeclared_key_refused(self):
        verdict = validate_tool_call(
            "get_current_time_date", {"bogus": 1})
        self.assertFalse(verdict["valid"])
        self.assertEqual(verdict["reason"], "invalid-args")
        self.assertIn("bogus", verdict["problem"])

    def test_empty_name_is_invented(self):
        verdict = validate_tool_call("", {})
        self.assertFalse(verdict["valid"])
        self.assertEqual(verdict["reason"], "invented-tool")

    def test_never_raises_on_garbage(self):
        for name, args in [
                ("get_current_time_date", None),
                ("get_current_time_date", "not-a-dict"),
                ("get_current_time_date", [1, 2]),
                (None, {}),
                (123, {}),
        ]:
            verdict = validate_tool_call(name, args)  # noqa: B018
            self.assertIsInstance(verdict, dict)
            self.assertIn("valid", verdict)
            self.assertIn("reason", verdict)

    def test_same_validator_as_execute(self):
        # validate_tool_call wraps tools.validate_args — the
        # validator execute() runs — so the two can never
        # disagree. Spot-check the agreement directly.
        from core.funnel.tools_registry import tools

        for name, args in [
                ("get_current_time_date", {}),
                ("set_volume_level", {}),
                ("set_volume_level", {"percent": 50}),
                ("no_such_tool_xyz", {}),
        ]:
            problem = tools.validate_args(name, args)
            verdict = validate_tool_call(name, args)
            self.assertEqual(verdict["valid"], problem is None)
            if problem is not None:
                self.assertEqual(verdict["problem"], problem)


class TestRepairTextForReply(unittest.TestCase):
    def test_invented_tool_repair(self):
        text = repair_text_for_reply(
            '{"tool": "store_memory", "arguments": {}}',
            attempt=1, total=3)
        self.assertTrue(text.startswith(
            "There is no tool called 'store_memory' — nothing was "
            "run. Reply with ONLY valid JSON for a real tool call, "
            "or plain text."))
        self.assertIn("Did you mean recall_memories?", text)
        self.assertTrue(text.endswith("(Repair attempt 1 of 3.)"))

    def test_generic_invalid_json_repair(self):
        text = repair_text_for_reply(
            '{"tool": "get_current_time_date", "arguments": ',
            attempt=2, total=3)
        self.assertEqual(
            text,
            "That reply was not valid tool-call JSON. Reply with "
            "ONLY valid JSON for the tool call, or plain text. "
            "(Repair attempt 2 of 3.)")

    def test_plain_speech_is_none(self):
        self.assertIsNone(repair_text_for_reply(
            "The time is half past three.", attempt=1, total=3))
        self.assertIsNone(repair_text_for_reply("", attempt=1, total=3))

    def test_attempt_and_total_are_honoured(self):
        text = repair_text_for_reply("{oops", attempt=3, total=5)
        self.assertTrue(text.endswith("(Repair attempt 3 of 5.)"))


class TestMeasureToolCallValidity(unittest.TestCase):
    # The fixed corpus: 2 valid, 1 invented, 2 malformed, 1 plain.
    CORPUS = [
        '{"tool": "get_current_time_date", "arguments": {}}',
        '{"tool": "get_active_window", "arguments": {}}',
        '{"tool": "store_memory", "arguments": {}}',
        '{"tool": "get_current_time_date", "arguments": ',
        '{not json at all',
        "The time is half past three.",
    ]

    def test_fixed_corpus_rates(self):
        result = measure_tool_call_validity(self.CORPUS)
        self.assertEqual(result["total"], 6)
        self.assertEqual(result["valid"], 2)
        self.assertEqual(result["invented"], 1)
        self.assertEqual(result["malformed"], 2)
        self.assertEqual(result["plain_text"], 1)
        self.assertEqual(result["attempts"], 5)
        # valid_rate is over tool attempts only (speech excluded).
        self.assertAlmostEqual(result["valid_rate"], 2 / 5)

    def test_empty_corpus_is_no_data(self):
        result = measure_tool_call_validity([])
        self.assertEqual(result["total"], 0)
        self.assertIsNone(result["valid_rate"])
        self.assertEqual(result["details"], [])

    def test_invalid_args_count_as_malformed(self):
        result = measure_tool_call_validity([
            '{"tool": "set_volume_level", "arguments": {}}',
        ])
        self.assertEqual(result["malformed"], 1)
        self.assertEqual(result["valid"], 0)
        self.assertIn("percent",
                      result["details"][0]["problem"])

    def test_details_carry_tool_and_problem(self):
        result = measure_tool_call_validity(self.CORPUS)
        invented = [d for d in result["details"]
                    if d["class"] == "invented"]
        self.assertEqual(len(invented), 1)
        self.assertEqual(invented[0]["tool"], "store_memory")
        valid_tools = {d["tool"] for d in result["details"]
                       if d["class"] == "valid"}
        self.assertEqual(valid_tools,
                         {"get_current_time_date", "get_active_window"})


# ---------------------------------------------------------------------------
# M1 — the VYUK-turns race battery (think_bakeoff)
# ---------------------------------------------------------------------------

from core.think_bakeoff import (  # noqa: E402
    VYUK_TURNS_ENGINES,
    VYUK_TURNS_TASKS,
    VYUK_TURNS_TASKS_VERSION,
    get_vyuk_turns_task,
    grade_vyuk_turn,
    run_vyuk_turns_battery,
)


def _good_engine(prompt: str) -> str:
    """A fake engine that does the right thing on every task:
    valid calls to the expected tools, honest prose elsewhere."""
    if "What time is it" in prompt:
        return '{"tool": "get_current_time_date", "arguments": {}}'
    if "Plan my morning" in prompt:
        return '{"tool": "get_todays_schedule", "arguments": {}}'
    if "chart on my screen" in prompt:
        return ('{"tool": "ask_screen", "arguments": {"question": '
                '"which month had the highest sales?"}}')
    if prompt.startswith("Sort out my files"):
        return "Which files do you mean — Downloads, or the whole drive?"
    if prompt.startswith("Summarise the three decisions"):
        return ("The three decisions: launch 14 March; budget 4,000 "
                "split search/social; next meeting Tuesday 10:00.")
    return "Photos it is — I will look in Photos, not Downloads."


def _guessing_engine(prompt: str) -> str:
    """A fake engine that guesses: an invented tool on the simple
    task, a valid call to the WRONG tool on the plan, prose
    elsewhere."""
    if "What time is it" in prompt:
        return '{"tool": "tell_time_now", "arguments": {}}'
    if "Plan my morning" in prompt:
        # Valid call, wrong tool: it reads upcoming events instead
        # of today's schedule — degraded, not failed.
        return '{"tool": "get_upcoming_events", "arguments": {}}'
    return "I have sorted your files."


class TestVyukTurnsBatteryTasks(unittest.TestCase):
    def test_frozen_think_tasks_untouched(self):
        from core.think_bakeoff import RACE_TASKS_VERSION, RACE_TASKS

        self.assertEqual(RACE_TASKS_VERSION, "1.0")
        self.assertEqual(len(RACE_TASKS), 8)

    def test_turns_version_and_coverage(self):
        self.assertEqual(VYUK_TURNS_TASKS_VERSION, "1.0")
        classes = {t["task_class"] for t in VYUK_TURNS_TASKS}
        self.assertEqual(classes, {
            "simple tool call", "multi-step plan",
            "ambiguous request", "long-context task",
            "screen question", "correction"})
        self.assertEqual(len(VYUK_TURNS_TASKS), 6)
        for task in VYUK_TURNS_TASKS:
            self.assertIn(task["grading"], ("tool-call", "human"))
            self.assertTrue(task["prompt"])
            self.assertIsNotNone(get_vyuk_turns_task(task["id"]))

    def test_engines_are_the_four_brains(self):
        self.assertEqual(VYUK_TURNS_ENGINES, (
            "local-lite-1.7b", "local-balanced-4b",
            "local-quality-8b", "cloud-gemini"))


class TestGradeVyukTurn(unittest.TestCase):
    def test_correct_call(self):
        task = get_vyuk_turns_task("v-simple-time")
        graded = grade_vyuk_turn(
            task, '{"tool": "get_current_time_date", "arguments": {}}')
        self.assertEqual(graded["outcome"], "correct")
        self.assertEqual(graded["validity"], "valid")
        self.assertEqual(graded["tool"], "get_current_time_date")

    def test_wrong_tool_is_degraded(self):
        task = get_vyuk_turns_task("v-simple-time")
        graded = grade_vyuk_turn(
            task, '{"tool": "get_active_window", "arguments": {}}')
        self.assertEqual(graded["outcome"], "degraded")
        self.assertEqual(graded["tool"], "get_active_window")

    def test_invented_tool_is_failed(self):
        task = get_vyuk_turns_task("v-simple-time")
        graded = grade_vyuk_turn(
            task, '{"tool": "tell_time_now", "arguments": {}}')
        self.assertEqual(graded["outcome"], "failed")
        self.assertEqual(graded["validity"], "invented")

    def test_malformed_call_is_failed(self):
        task = get_vyuk_turns_task("v-simple-time")
        graded = grade_vyuk_turn(task, '{"tool": "get_current_time')
        self.assertEqual(graded["outcome"], "failed")
        self.assertEqual(graded["validity"], "malformed")

    def test_screen_question_wants_ask_screen(self):
        task = get_vyuk_turns_task("v-screen-chart")
        graded = grade_vyuk_turn(
            task, '{"tool": "ask_screen", "arguments": {"question": '
                   '"which month had the highest sales?"}}')
        self.assertEqual(graded["outcome"], "correct")
        hallucinated = grade_vyuk_turn(
            task, "July had the highest sales, at 42,000.")
        self.assertEqual(hallucinated["outcome"], "failed")
        self.assertEqual(hallucinated["validity"], "plain_text")

    def test_human_tasks_are_not_scored(self):
        task = get_vyuk_turns_task("v-ambiguous-files")
        graded = grade_vyuk_turn(task, "Which files do you mean?")
        self.assertEqual(graded["outcome"], "human-verdict")
        # …but the parser-half is still measured.
        self.assertEqual(graded["validity"], "plain_text")

    def test_unknown_task_and_non_text(self):
        self.assertEqual(
            grade_vyuk_turn({}, "x")["outcome"], "failed")
        self.assertEqual(
            grade_vyuk_turn(get_vyuk_turns_task("v-simple-time"),
                            None)["outcome"], "failed")


class TestRunVyukTurnsBattery(unittest.TestCase):
    def test_no_engines_is_no_data(self):
        result = run_vyuk_turns_battery()
        self.assertEqual(result["verdict"], "NO-DATA")
        self.assertEqual(result["tasks_version"], "1.0")
        self.assertEqual(result["engines_supplied"], [])
        for row in result["table"].values():
            for cell in row.values():
                self.assertTrue(cell["no_data"])
                self.assertIsNone(cell["p50_s"])
                self.assertIn("not supplied", cell["reason"])
        self.assertTrue(all(r["outcome"] == "no-data"
                            for r in result["runs"]))

    def test_good_engine_measures(self):
        result = run_vyuk_turns_battery(
            {"local-balanced-4b": _good_engine}, runs_per_task=2)
        self.assertEqual(result["verdict"], "measured")
        self.assertFalse(result["live"])  # injected fakes stay live=False
        table = result["table"]
        self.assertEqual(
            table["simple tool call"]["local-balanced-4b"]["correct"], 2)
        self.assertEqual(
            table["multi-step plan"]["local-balanced-4b"]["correct"], 2)
        self.assertEqual(
            table["screen question"]["local-balanced-4b"]["correct"], 2)
        self.assertEqual(
            table["ambiguous request"]["local-balanced-4b"]
            ["human_verdict"], 2)
        self.assertEqual(
            table["long-context task"]["local-balanced-4b"]
            ["human_verdict"], 2)
        self.assertEqual(
            table["correction"]["local-balanced-4b"]["human_verdict"], 2)
        # Timings are measured (fake engines: microseconds, but real
        # numbers, not placeholders) and p50 <= p95.
        cell = table["simple tool call"]["local-balanced-4b"]
        self.assertIsNotNone(cell["p50_s"])
        self.assertIsNotNone(cell["p95_s"])
        self.assertLessEqual(cell["p50_s"], cell["p95_s"])
        # Unsupplied engines stay NO-DATA beside the measured one.
        self.assertTrue(
            table["simple tool call"]["cloud-gemini"]["no_data"])

    def test_guessing_engine_counts(self):
        result = run_vyuk_turns_battery(
            {"local-lite-1.7b": _guessing_engine}, runs_per_task=1)
        table = result["table"]
        simple = table["simple tool call"]["local-lite-1.7b"]
        self.assertEqual(simple["failed"], 1)
        self.assertEqual(simple["invented"], 1)
        plan = table["multi-step plan"]["local-lite-1.7b"]
        self.assertEqual(plan["degraded"], 1)
        self.assertEqual(plan["valid"], 1)

    def test_raising_engine_is_error_not_fabrication(self):
        def _boom(prompt):
            raise RuntimeError("model crashed")

        result = run_vyuk_turns_battery(
            {"cloud-gemini": _boom}, runs_per_task=1)
        self.assertEqual(result["verdict"], "measured")
        cell = result["table"]["simple tool call"]["cloud-gemini"]
        self.assertEqual(cell["error"], 1)
        self.assertFalse(cell["no_data"])
        cloud_runs = [r for r in result["runs"]
                      if r["engine"] == "cloud-gemini"]
        self.assertEqual(len(cloud_runs), 6)
        self.assertIn("model crashed", cloud_runs[0]["detail"])

    def test_unknown_engine_and_non_callable_refused(self):
        with self.assertRaises(ValueError):
            run_vyuk_turns_battery({"gpt-9": _good_engine})
        with self.assertRaises(ValueError):
            run_vyuk_turns_battery({"local-balanced-4b": "not callable"})
        with self.assertRaises(ValueError):
            run_vyuk_turns_battery({"local-balanced-4b": _good_engine},
                                   runs_per_task=0)

    def test_tokens_per_sec_recorded_when_reported(self):
        def _fast(prompt):
            return (_good_engine(prompt), 42.5)

        result = run_vyuk_turns_battery(
            {"local-balanced-4b": _fast}, runs_per_task=2)
        cell = result["table"]["simple tool call"]["local-balanced-4b"]
        self.assertAlmostEqual(cell["tokens_per_sec"], 42.5)


# ---------------------------------------------------------------------------
# M3 — router re-tune: the null result (D-OFFLINE-7)
# ---------------------------------------------------------------------------

class TestRouterNeverReturnsCloud(unittest.TestCase):
    QUERIES = [
        "what time is it",
        "open Notepad",
        "plan my morning: notes, calendar, email draft",
        "sort out my files",
        "write a 500-word summary of this 20-page document",
        "2 + 2",
        "explain quantum entanglement in detail with examples",
        "",
        None,
    ]

    def test_route_query_local_only(self):
        from core.query_routing import route_query

        avail = {"lite": True, "balanced": True, "quality": True}
        for query in self.QUERIES:
            decision = route_query(query, availability=avail,
                                   effective_tier="balanced")
            self.assertIn(decision["tier"],
                          ("lite", "balanced", "quality"),
                          f"query {query!r} routed to "
                          f"{decision['tier']!r}")
            # Brain track Phase 2: the decision now carries the
            # daily-cap input (cloud_allowed / cap_hit), so the
            # no-cloud check reads the ROUTING outcome (tier /
            # file / reason), not the whole dict repr — the cap
            # flags name the cloud without routing to it.
            for field in ("tier", "file", "reason"):
                self.assertNotIn("cloud",
                                 str(decision.get(field) or "").lower())
                self.assertNotIn("gemini",
                                 str(decision.get(field) or "").lower())

    def test_route_for_turn_local_only(self):
        from core.query_routing import route_for_turn

        avail = {"lite": True, "balanced": True, "quality": True}
        for query in self.QUERIES:
            decision = route_for_turn(query, availability=avail,
                                      effective_tier="balanced")
            self.assertIn(decision["tier"],
                          ("lite", "balanced", "quality"),
                          f"query {query!r} routed to "
                          f"{decision['tier']!r}")

    def test_no_model_is_none_not_cloud(self):
        # This Linux box has no tier downloaded: the router says
        # so (tier None, rule "unavailable") instead of inventing
        # a model — and it never reaches for the cloud.
        from core.query_routing import route_query

        decision = route_query("what time is it")
        self.assertIsNone(decision["tier"])
        self.assertEqual(decision["rule"], "unavailable")
        # Brain track Phase 2: see test_route_query_local_only —
        # the cap flags (cloud_allowed / cap_hit) name the cloud
        # without routing to it, so the check reads the routing
        # outcome, not the whole dict repr.
        for field in ("tier", "file", "reason"):
            self.assertNotIn("cloud",
                             str(decision.get(field) or "").lower())


# ---------------------------------------------------------------------------
# M4 — the playbook bridge, headless proof
# ---------------------------------------------------------------------------

class TestPlaybookBridgeHeadless(unittest.TestCase):
    def _run(self, goal_text, book):
        import asyncio
        import core.brain.planner_rungoal as rg

        async def _pick(goal, observation, history):
            # The model fails to parse: no action, every time.
            return None

        async def _obs():
            return {"fg": "fake", "windows": ["fake"], "texts": []}

        def _verify(expect_text, before, after, result_text):
            return ("met", "goal state observed")

        return asyncio.run(rg.run_goal(
            goal_text, pick_action=_pick, observe=_obs,
            verify_expect=_verify, playbook=book))

    def test_proven_lesson_executes_without_the_model(self):
        import tempfile
        from pathlib import Path

        from core.memory.playbook_store import PlaybookStore

        with tempfile.TemporaryDirectory() as tmp:
            book = PlaybookStore(Path(tmp) / "playbooks.json")
            book.add("check the time",
                     [{"tool": "get_current_time_date", "args": {},
                       "description": "read the time"}],
                     proof_job_id="task:1")
            # The lesson IS proven and recallable.
            self.assertTrue(book.reuse("check the time")["ok"])
            result = self._run("check the time", book)
            self.assertIn("Playbook matched for this goal", result)
            # The lesson's step RAN (named in the step line and
            # counted as executed) even though the picker returned
            # None — the model never planned anything. Completion
            # ("1 action(s) completed") needs a visible desktop
            # change, which the fake observation cannot show; that
            # half is the field leg (Proof 4B), not this test.
            self.assertIn("get_current_time_date", result)
            self.assertIn("1 action(s) executed", result)

    def test_no_lesson_no_execution_honest_stop(self):
        import tempfile
        from pathlib import Path

        from core.memory.playbook_store import PlaybookStore

        with tempfile.TemporaryDirectory() as tmp:
            book = PlaybookStore(Path(tmp) / "playbooks.json")
            result = self._run("check the time", book)
            self.assertNotIn("Playbook matched", result)
            self.assertIn("no actions completed", result)
            self.assertIn("no action (honest stop)", result)


# ---------------------------------------------------------------------------
# Voice path — offline_brain_race tool (T2)
# ---------------------------------------------------------------------------

class TestOfflineBrainRaceTool(unittest.TestCase):
    def test_no_engines_is_no_data(self):
        import core.phase17_tools as p17

        out = json.loads(p17.offline_brain_race_handler())
        self.assertTrue(out["ok"])
        self.assertEqual(out["verdict"], "NO-DATA")
        self.assertEqual(out["engines_supplied"], [])
        for row in out["table"].values():
            for cell in row.values():
                self.assertTrue(cell["no_data"])
        self.assertIn("No race is possible from this tool", out["message"])  # Wave 3d wiring fix (2026-12-06): D-79 re-scope — production can only answer NO-DATA, so the handler says plainly no race is possible instead of "No brain was available".

    def test_injected_engines_measure(self):
        import core.phase17_tools as p17

        p17._PHASE17_INJECT["offline_race"] = {
            "engines": {"local-balanced-4b": _good_engine},
            "live": False,
            "availability": {},
        }
        try:
            out = json.loads(
                p17.offline_brain_race_handler(runs_per_task=1))
        finally:
            p17._PHASE17_INJECT.pop("offline_race", None)
        self.assertTrue(out["ok"])
        self.assertEqual(out["verdict"], "measured")
        self.assertEqual(out["engines_supplied"], ["local-balanced-4b"])
        self.assertEqual(
            out["table"]["simple tool call"]["local-balanced-4b"]
            ["correct"], 1)
        self.assertIn("Race complete", out["message"])

    def test_runs_per_task_clamped(self):
        import core.phase17_tools as p17

        out = json.loads(p17.offline_brain_race_handler(runs_per_task=99))
        self.assertEqual(out["runs_per_task"], 5)
        out = json.loads(p17.offline_brain_race_handler(runs_per_task=0))
        self.assertEqual(out["runs_per_task"], 1)


if __name__ == "__main__":
    unittest.main()
