"""Phase 9 — Proof 2: build-an-app loop (plan §5b, §6).

The LIVE proof can only happen on the user's real Windows PC,
by voice alone, which this Linux lab does not have. So this
file proves the fix loop end-to-end headlessly — and says so
in every test name and docstring. What is REAL: the file tool
(``write_file``) and the shell (``run_command``) go through
the REAL funnel executor (``funnel_tool_executor`` over the
live registry, with the test's approving confirm handler
standing in for the human confirm — the handler approves only
because the executor wrapper confines every call to the
scratch dir first); the files land on a real disk in a real
scratch app under ``/tmp``; the tests run in a real Python
subprocess; the failures are real ``unittest`` failures; the
fix is a real file rewrite; the green is a real exit code 0.
What is SIMULATED: the brain. ``live_chain`` runs the loop,
but the step builder — which function to fix, from the failure
just read — is a deterministic spec-driven stand-in for the
brain (it holds the app's spec in the chain state and rewrites
the failing function from it). A real brain's fix judgement is
NOT proven here; the live field check proves that. What is
NOT the proof: the screen. On Linux the failure is read from
the test log file and the run's captured output text, not from
pixels — the Windows live run must still prove the same loop
when the terminal is a real window (§7).

- full loop: "build me a habit tracker" scaffolds a small
  habit-tracker app, writes its tests, runs them green, and
  commits locally — through ``live_chain`` only.
- fix loop: the first draft ships with a real off-by-one in
  ``streak`` (the deliberate break); the run goes red, the
  chain reads the failure out of the log, fixes the function
  the failure names, re-runs green, and commits.
- break-after-green: a green app is broken afterwards by a
  bad edit, and a second loop repairs it green — the task's
  literal shape.
- stop rule: when the spec itself is wrong, three fix
  attempts all stay red and the chain halts and asks the user
  instead of looping forever (N=3, plan §4f).
- stop word mid-loop: no further step runs after "stop".
- honesty pins: the funnel reports ``ok True`` for a red run
  (L1 — the chain never treats ``ok`` as green; the judge
  reads the echoed exit code), and ``run_command`` truncates
  long output at ~1500 chars so neither head nor tail mode
  keeps both the exit code and the failure text (hence the
  log-file shape: tests write to ``test-output.log`` and echo
  ``VYUK_EXIT:$?``).
- ``live_chain`` stores a failed step's result in state
  (teach.py fix, §12 entry 6): a failed step's output is the
  next iteration's fix input, and dropping it left the driver
  with a halt reason but no failure text.

Budgets (plan §4e): <= 60 s per fix iteration (p95:
write + run + read failure + fix); full loop
(scaffold -> green tests) <= 10 min for a small app.
"""

import os
import re
import shutil
import statistics
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import confirm_gate  # noqa: E402
from core.brain.teach import live_chain  # noqa: E402
from core.w8_wiring_funnel import funnel_tool_executor  # noqa: E402

#: The voice command, exactly as spoken. There is no
#: ``build_app`` registry tool and this proof builds none — the
#: voice entry in production is the brain's normal multi-turn
#: tool use (``write_file`` / ``run_command`` in sequence), with
#: this loop as its pattern. The headless proof drives the same
#: builder directly, the way 9c drove ``start_game_session``.
VOICE_COMMAND = "build me a habit tracker"

#: The test command, in the log-file shape (§12, entry 7):
#: the tests write their full output to ``test-output.log``
#: (complete, re-readable, never truncated) and the shell
#: echoes the tests' own exit code as its last line — the
#: shell's own "Exit code 0:" is the echo's, not the tests',
#: and the funnel's ``ok`` is True even for a red run (L1),
#: so the ONLY truth the judge reads is ``VYUK_EXIT``.
_RUN_COMMAND = ("python3 -m unittest test_habit -v "
                "> test-output.log 2>&1; echo VYUK_EXIT:$?")

#: The final step (plan §5b: "commit to GitHub"). Headless
#: this is a LOCAL commit only — no push is attempted, ever:
#: pushes are forbidden on build branches, and there are no
#: GitHub credentials on this box. The push is a separate
#: owner step on the real PC. The commit is IDEMPOTENT (§12,
#: entry 8): a fix that restores the file to its previously
#: committed bytes leaves nothing to commit, and ``git commit``
#: exits 1 on that — so the step commits only when the index
#: actually differs, and exits 0 either way, because "the green
#: app is committed" is true in both cases.
_COMMIT_COMMAND = (
    "git init -q && git add habit.py test_habit.py && "
    "(git diff --cached --quiet || "
    "git -c user.name=\"vyuk-proof\" "
    "-c user.email=\"proof@local\" "
    "commit -qm \"build me a habit tracker\")")

MAX_FIX_ATTEMPTS = 3

# ---------------------------------------------------------------------------
# The scratch app — one-line idea, small on purpose. The functions
# are separate constants so the spec (correct) and the draft
# (buggy) differ in exactly one function, and the fixer can
# rewrite one function from the spec.
# ---------------------------------------------------------------------------

_HABIT_HEADER = '''"""Habit tracker — the Proof 2 scratch app.

One-line idea: "build me a habit tracker". Small on purpose: a
store (habit name -> set of days), four functions, five tests.
The chain writes this file, runs the tests, reads the failures,
fixes, and re-runs — the fix loop, proved on VYUK's home turf
(code) before it is trusted on a render.
"""

from datetime import timedelta
'''

_NEW_STORE = '''def new_store():
    """A fresh store: habit name -> set of completed days."""
    return {}'''

_ADD_HABIT = '''def add_habit(store, name):
    """Add a habit; a duplicate name is an error, never silent."""
    if name in store:
        raise ValueError("habit %r already exists" % name)
    store[name] = set()'''

_COMPLETE = '''def complete(store, name, day):
    """Mark habit ``name`` done on ``day`` (a datetime.date)."""
    if name not in store:
        raise KeyError(name)
    store[name].add(day)'''

_STREAK_CORRECT = '''def streak(store, name, today):
    """Consecutive days ending today, inclusive of today."""
    days = store[name]
    count = 0
    day = today
    while day in days:
        count += 1
        day -= timedelta(days=1)
    return count'''

#: The deliberate break (first draft / bad edit): the count
#: starts at yesterday, so today is never counted — the classic
#: off-by-one. ``test_streak_counts_today`` fails ``2 != 3`` and
#: ``test_streak_breaks_on_a_gap`` fails ``0 != 1``.
_STREAK_BUGGY = '''def streak(store, name, today):
    """Consecutive days ending today, inclusive of today."""
    days = store[name]
    count = 0
    day = today - timedelta(days=1)
    while day in days:
        count += 1
        day -= timedelta(days=1)
    return count'''

#: A differently-broken streak, for the stop-rule test: the spec
#: itself is wrong, so every fix rewrites the function and the
#: run stays red (``2 != 3`` — it counts every other day).
_STREAK_BROKEN_SPEC = '''def streak(store, name, today):
    """Consecutive days ending today, inclusive of today."""
    days = store[name]
    count = 0
    day = today
    while day in days:
        count += 1
        day -= timedelta(days=2)
    return count'''


def _join_app(*functions):
    return _HABIT_HEADER + "\n\n" + "\n\n\n".join(functions) + "\n"


HABIT_CORRECT = _join_app(_NEW_STORE, _ADD_HABIT, _COMPLETE,
                         _STREAK_CORRECT)
HABIT_BUGGY = _join_app(_NEW_STORE, _ADD_HABIT, _COMPLETE,
                        _STREAK_BUGGY)
HABIT_BROKEN_SPEC = _join_app(_NEW_STORE, _ADD_HABIT, _COMPLETE,
                              _STREAK_BROKEN_SPEC)

#: The spec the fixer rewrites from: function name -> correct
#: source. The headless stand-in for the brain's knowledge of
#: what the app is supposed to do.
SPEC_CORRECT = {"streak": _STREAK_CORRECT, "complete": _COMPLETE,
                "add_habit": _ADD_HABIT}
SPEC_BROKEN = {"streak": _STREAK_BROKEN_SPEC,
               "complete": _COMPLETE, "add_habit": _ADD_HABIT}

TEST_HABIT = '''"""Tests for the habit tracker — written by the chain, run by it."""
import unittest
from datetime import date, timedelta

from habit import add_habit, complete, new_store, streak


class TestHabitTracker(unittest.TestCase):
    def test_add_and_complete(self):
        store = new_store()
        add_habit(store, "run")
        day = date(2026, 12, 4)
        complete(store, "run", day)
        self.assertIn(day, store["run"])

    def test_add_duplicate_is_an_error(self):
        store = new_store()
        add_habit(store, "run")
        with self.assertRaises(ValueError):
            add_habit(store, "run")

    def test_streak_counts_today(self):
        store = new_store()
        add_habit(store, "run")
        today = date(2026, 12, 4)
        for back in range(3):
            complete(store, "run", today - timedelta(days=back))
        self.assertEqual(streak(store, "run", today), 3)

    def test_streak_breaks_on_a_gap(self):
        store = new_store()
        add_habit(store, "run")
        today = date(2026, 12, 4)
        complete(store, "run", today)
        complete(store, "run", today - timedelta(days=2))
        self.assertEqual(streak(store, "run", today), 1)

    def test_streak_zero_when_nothing_done(self):
        store = new_store()
        add_habit(store, "run")
        self.assertEqual(streak(store, "run", date(2026, 12, 4)), 0)


if __name__ == "__main__":
    unittest.main()
'''

# ---------------------------------------------------------------------------
# The fixer's pure logic: parse the failure, map it to a function,
# rewrite that function from the spec. This is the headless
# stand-in for the brain — deterministic, and honest about it.
# ---------------------------------------------------------------------------

_EXIT_RE = re.compile(r"VYUK_EXIT:(\d+)")
_FAIL_RE = re.compile(r"(?m)^(FAIL|ERROR): (\w+) \(")
_ASSERT_RE = re.compile(r"(?m)^AssertionError: (.*)$")

#: Failing-test name -> app function, by the behaviour the test
#: names. The fixer only ever rewrites a function the failure
#: itself points at; a test naming nothing in this table is
#: unmapped, and the chain halts and asks instead of guessing.
_FUNCTION_KEYWORDS = (("streak", "streak"),
                      ("complete", "complete"),
                      ("add", "add_habit"))


def _function_for_test(test_name):
    for keyword, func in _FUNCTION_KEYWORDS:
        if keyword in (test_name or ""):
            return func
    return None


def _parse_failure(text):
    """Failing tests + assertion out of a unittest log."""
    text = text or ""
    failing = [name for _kind, name in _FAIL_RE.findall(text)]
    assertions = _ASSERT_RE.findall(text)
    return {"failing_tests": failing,
            "assertion": assertions[-1] if assertions else "",
            "syntax_error": "SyntaxError" in text}


def _judge_run_text(text):
    """Green / red / halt from a run's result text.

    The ONLY truth is the echoed ``VYUK_EXIT`` code: the
    funnel's ``ok`` is True even when the tests fail (L1 — a
    non-raising handler return is a "success"), and the
    shell's own "Exit code 0:" is the echo's exit, not the
    tests'. A run with no exit code at all is a halt, never a
    guess: the command never really ran.
    """
    match = _EXIT_RE.search(text or "")
    if not match:
        return ("halt",
                "the test run returned no exit code, so I can't "
                "tell whether the tests passed — I stopped rather "
                "than claim a result I did not read.")
    if match.group(1) == "0":
        return ("green", "all tests passed (exit 0)")
    return ("red", "the tests are red (exit %s)" % match.group(1))


def _replace_function(source, name, new_source):
    """Replace one top-level ``def name(...):`` block, keeping
    the file's exact blank-line spacing. None when the function
    is not in the file — the caller halts, it never invents a
    function to replace."""
    pattern = re.compile(r"(?ms)^def %s\(.*?(?=^def |\Z)"
                         % re.escape(name))
    match = pattern.search(source)
    if not match:
        return None
    head, tail = source[:match.start()], source[match.end():]
    matched = match.group(0)
    trailing = matched[len(matched.rstrip("\n")):]
    return head + new_source.rstrip("\n") + trailing + tail


def _fix_from_failure(state):
    """The fix, from the failure just read: the first failing
    test names a function, and the spec rewrites it. Returns
    ``(new_source, func, test_name)`` or ``(None, None, None)``
    when the failure names nothing the fixer knows — which is
    a halt-and-ask, never a guessed edit."""
    failure = state.get("failure") or {}
    app_source = (state.get("app_file") or {}).get("content") or ""
    spec = state.get("spec") or {}
    for test_name in failure.get("failing_tests") or []:
        func = _function_for_test(test_name)
        if func is None or func not in spec:
            continue
        patched = _replace_function(app_source, func, spec[func])
        if patched is None:
            continue
        return patched, func, test_name
    return None, None, None


def _read_failure(state):
    """The read step: the failure text out of the test log file
    on disk — the full log, never truncated, never from memory."""
    path = os.path.join(state["app_dir"], "test-output.log")
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        return {"ok": False,
                "reason": "the test log could not be read (%s)" % exc}
    parsed = _parse_failure(text)
    if (not parsed["failing_tests"] and not parsed["syntax_error"]
            and "Traceback" not in text):
        return {"ok": False,
                "reason": "the test log has no failing test I can "
                          "read — I stopped rather than guess what "
                          "failed."}
    return {"ok": True, **parsed}


def _read_app_file(args):
    """The read step: the app file back from disk, so the fix is
    computed from the file's actual current bytes, never from a
    remembered copy."""
    path = str(args.get("path") or "")
    try:
        content = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        return {"ok": False,
                "reason": "the app file could not be read (%s)" % exc}
    return {"ok": True, "path": path, "content": content}


def _judge_run(state):
    """The judge (builder glue, not a tool call): the run's
    stored result text decides green / red / halt."""
    result = (state.get("last_run") or {}).get("result") or ""
    return _judge_run_text(result)


def _make_build_builder(state):
    """The loop's step builder for ``live_chain()`` — a phase
    machine, like the game driver's turn builder: scaffold ->
    run -> judge -> (read failure -> read file -> fix -> run)*
    -> commit. The judge is builder glue; every effectful step
    goes through the funnel executor; every read resolves
    through the driver's reads table. The stop rule lives here:
    after ``max_fix_attempts`` red runs the builder returns a
    halt that asks the user, and no further fix is built."""
    def builder(_state):
        now = time.monotonic()
        prev = state.pop("_prev", None)
        if prev is not None:
            step_name, stage, started = prev
            state["_step_log"].append({
                "step": step_name, "stage": stage,
                "ms": round((now - started) * 1000.0, 1)})
        phase = state.get("_phase", "scaffold_app")
        app_dir = state["app_dir"]
        if phase == "scaffold_app":
            state["_phase"] = "scaffold_tests"
            state["_prev"] = ("write habit.py", "write_ms", now)
            return {"tool": "write_file",
                    "args": {"filepath": os.path.join(app_dir,
                                                      "habit.py"),
                             "content": state["draft_habit"]},
                    "verify": {"kind": "ok"},
                    "store_as": "scaffold_app",
                    "detail": "scaffold: write habit.py (first draft)"}
        if phase == "scaffold_tests":
            state["_phase"] = "run"
            state["_prev"] = ("write test_habit.py", "write_ms", now)
            return {"tool": "write_file",
                    "args": {"filepath": os.path.join(
                        app_dir, "test_habit.py"),
                             "content": TEST_HABIT},
                    "verify": {"kind": "ok"},
                    "store_as": "scaffold_tests",
                    "detail": "scaffold: write test_habit.py"}
        if phase == "run":
            state["_phase"] = "judge"
            state["_prev"] = ("run tests", "run_ms", now)
            return {"tool": "run_command",
                    "args": {"command": _RUN_COMMAND,
                             "confirm": True,
                             "working_directory": app_dir},
                    "verify": {"kind": "ok"},
                    "store_as": "last_run",
                    "detail": ("run the tests, logging output to "
                               "test-output.log")}
        if phase == "judge":
            verdict, detail = _judge_run(state)
            state["judgements"].append({
                "iteration": state["fix_attempts"],
                "verdict": verdict, "detail": detail})
            if verdict == "green":
                state["_phase"] = "done"
                state["_prev"] = ("commit", "commit_ms", now)
                return {"tool": "run_command",
                        "args": {"command": _COMMIT_COMMAND,
                                 "confirm": True,
                                 "working_directory": app_dir},
                        "verify": {"kind": "field_contains",
                                   "field": "result",
                                   "substring": "Exit code 0:"},
                        "store_as": "commit",
                        "detail": "commit the green app locally "
                                  "(no push)"}
            if verdict == "halt":
                return {"halt": detail}
            if state["fix_attempts"] >= state["max_fix_attempts"]:
                return {"halt": (
                    "I tried %d fixes and the tests are still red "
                    "(%s), so I stopped and am asking you instead "
                    "of looping forever."
                    % (state["max_fix_attempts"], detail))}
            state["_phase"] = "read_failure"
            state["_prev"] = ("read failure", "read_ms", now)
            return {"read": "read_failure", "args": {},
                    "verify": {"kind": "field_equals", "field": "ok",
                               "value": True},
                    "store_as": "failure",
                    "detail": "read the failure out of "
                              "test-output.log"}
        if phase == "read_failure":
            state["_phase"] = "read_app"
            state["_prev"] = ("read habit.py", "read_ms", now)
            return {"read": "read_app_file",
                    "args": {"path": os.path.join(app_dir,
                                                  "habit.py")},
                    "verify": {"kind": "field_equals", "field": "ok",
                               "value": True},
                    "store_as": "app_file",
                    "detail": ("read habit.py back from disk before "
                               "fixing it")}
        if phase == "read_app":
            patched, func, test_name = _fix_from_failure(state)
            if patched is None:
                return {"halt": (
                    "I read the failure but I can't tell which part "
                    "of the app it points at, so I stopped and am "
                    "asking you instead of guessing a fix.")}
            state["fix_attempts"] += 1
            state["_phase"] = "run"
            state["_prev"] = ("fix " + func, "fix_ms", now)
            return {"tool": "write_file",
                    "args": {"filepath": os.path.join(app_dir,
                                                      "habit.py"),
                             "content": patched},
                    "verify": {"kind": "ok"},
                    "store_as": "last_fix",
                    "detail": ("fix %s for failing test %s "
                               "(attempt %d of %d)"
                               % (func, test_name,
                                  state["fix_attempts"],
                                  state["max_fix_attempts"]))}
        # phase == "done": the commit step has landed.
        return None

    return builder


def _iterations_from_log(step_log):
    """Split the builder's step log into fix iterations at each
    run step: iteration 0 is scaffold + first run, each later
    iteration is read + fix + run. A trailing slice with no run
    step is the post-loop commit, not an iteration."""
    iterations = []
    current = []
    for entry in step_log:
        current.append(entry)
        if entry["step"] == "run tests":
            iterations.append(current)
            current = []
    return iterations


def _p95(values):
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = max(0, min(len(ordered) - 1, int(0.95 * len(ordered))))
    return float(ordered[index])


class _BuildLoopMixin:
    """One scratch app per test, in a fresh /tmp dir; the
    approving confirm handler is the test standing in for the
    human confirm, and the executor confines every call to the
    scratch dir before the real funnel ever sees it."""

    def setUp(self):
        super().setUp()
        self._tmpdir = tempfile.mkdtemp(prefix="vyuk-proof-2-")
        self._app_dir = os.path.join(self._tmpdir, "habit-tracker")
        os.makedirs(self._app_dir, exist_ok=True)
        self._handler_calls = []

        def handler(name, summary):
            self._handler_calls.append(name)
            return True

        confirm_gate.register_handler(handler)

    def tearDown(self):
        try:
            confirm_gate.register_handler(None)
        finally:
            shutil.rmtree(self._tmpdir, ignore_errors=True)
        super().tearDown()

    def _is_under(self, path):
        root = os.path.realpath(self._tmpdir)
        target = os.path.realpath(str(path))
        return target == root or target.startswith(root + os.sep)

    def _executor(self, state):
        def executor(tool, args):
            if tool == "write_file":
                if not self._is_under(args.get("filepath") or ""):
                    raise ValueError(
                        "write outside the scratch dir refused: "
                        "%r" % (args.get("filepath"),))
            elif tool == "run_command":
                if not self._is_under(
                        args.get("working_directory") or ""):
                    raise ValueError(
                        "run outside the scratch dir refused: "
                        "%r" % (args.get("working_directory"),))
                command = str(args.get("command") or "")
                if not (command.startswith("python3 -m unittest")
                        or command.startswith("python3 -c")
                        or command.startswith("git ")):
                    raise ValueError(
                        "command outside the proof's allowlist "
                        "refused: %r" % command)
            else:
                raise ValueError("unknown tool %r" % (tool,))
            result = funnel_tool_executor(tool, args)
            if (tool == "run_command"
                    and state.get("stop_after_run")):
                # The stop word, arriving mid-loop: the chain
                # halts at its next step boundary, never mid-step.
                state["stop_requested"] = True
            return result

        return executor

    def _new_state(self, *, draft_habit, spec=None, phase="scaffold_app"):
        return {
            "request": VOICE_COMMAND,
            "app_dir": self._app_dir,
            "spec": spec or dict(SPEC_CORRECT),
            "draft_habit": draft_habit,
            "fix_attempts": 0,
            "max_fix_attempts": MAX_FIX_ATTEMPTS,
            "judgements": [],
            "_step_log": [],
            "_phase": phase,
            "stop_requested": False,
            "stop_after_run": False,
        }

    def _run_loop(self, state):
        builder = _make_build_builder(state)
        reads = {"read_failure": lambda args: _read_failure(state),
                 "read_app_file": lambda args: _read_app_file(args)}
        started = time.monotonic()
        result = live_chain(
            builder, self._executor(state), state, reads=reads,
            available_tools=["write_file", "run_command"],
            stop_check=lambda: bool(state.get("stop_requested")),
            max_steps=40)
        state["_wall_ms"] = round(
            (time.monotonic() - started) * 1000.0, 1)
        return result

    def _assert_budgets(self, state):
        """§4e: <= 60 s per fix iteration (p95), full loop
        <= 10 min. Returns the iteration totals for the record."""
        iterations = _iterations_from_log(state["_step_log"])
        totals = [round(sum(e["ms"] for e in it), 1)
                  for it in iterations]
        self.assertTrue(totals, "no fix iteration was recorded")
        self.assertLessEqual(
            _p95(totals), 60000.0,
            "p95 iteration %s ms over the 60 s budget (totals %s)"
            % (_p95(totals), totals))
        self.assertLessEqual(
            state["_wall_ms"], 600000.0,
            "full loop %s ms over the 10 min budget"
            % state["_wall_ms"])
        return totals


class TestBuildAppProofFullLoop(_BuildLoopMixin, unittest.TestCase):
    def test_scaffold_to_green(self):
        # The baseline: a correct first draft scaffolds, runs
        # green, and commits — write -> run -> judge -> commit,
        # through live_chain only, no fix needed.
        state = self._new_state(draft_habit=HABIT_CORRECT)
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result)
        self.assertEqual(state["judgements"],
                         [{"iteration": 0, "verdict": "green",
                           "detail": "all tests passed (exit 0)"}])
        habit_path = os.path.join(self._app_dir, "habit.py")
        self.assertEqual(Path(habit_path).read_text(),
                         HABIT_CORRECT)
        self.assertTrue(
            Path(os.path.join(self._app_dir,
                              "test_habit.py")).is_file())
        self.assertTrue(
            Path(os.path.join(self._app_dir, ".git")).is_dir(),
            "the loop commits the green app locally")
        kinds = [(e["kind"], e["name"])
                 for e in result.step_results]
        self.assertEqual(
            kinds,
            [("tool", "write_file"), ("tool", "write_file"),
             ("tool", "run_command"), ("tool", "run_command")])
        self.assertTrue(all(e["verified"] for e in result.step_results))
        totals = self._assert_budgets(state)
        self.assertEqual(len(totals), 1, totals)

    def test_fix_loop_repairs_the_deliberate_break(self):
        # The proof: the first draft ships with the off-by-one
        # in streak. The run goes red, the chain reads the
        # failure out of the log, fixes the function the failure
        # names, re-runs green, and commits.
        state = self._new_state(draft_habit=HABIT_BUGGY)
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result)
        self.assertEqual(state["fix_attempts"], 1)
        self.assertEqual(
            [j["verdict"] for j in state["judgements"]],
            ["red", "green"])
        self.assertIn("test_streak_counts_today",
                      (state.get("failure") or {}).get("failing_tests")
                      or [])
        self.assertEqual(
            (state.get("failure") or {}).get("assertion"), "2 != 3")
        habit_path = os.path.join(self._app_dir, "habit.py")
        self.assertEqual(Path(habit_path).read_text(),
                         HABIT_CORRECT)
        self.assertTrue(
            Path(os.path.join(self._app_dir, ".git")).is_dir())
        # The transcript is the per-step evidence: scaffold x2,
        # run, read failure, read file, fix, run, commit — every
        # step verified, the fix step naming the failing test.
        names = [(e["kind"], e["name"]) for e in result.step_results]
        self.assertEqual(
            names,
            [("tool", "write_file"), ("tool", "write_file"),
             ("tool", "run_command"), ("read", "read_failure"),
             ("read", "read_app_file"), ("tool", "write_file"),
             ("tool", "run_command"), ("tool", "run_command")])
        self.assertTrue(all(e["verified"] for e in result.step_results))
        fix_step = result.step_results[5]
        # The fixer takes the FIRST failing test in the log
        # (test_streak_breaks_on_a_gap runs before
        # test_streak_counts_today); both name streak, and the
        # one fix repairs both. The headline failure is still
        # in the failure list, asserted above.
        self.assertIn(
            (state.get("failure") or {}).get("failing_tests")[0],
            fix_step.get("detail") or "")
        totals = self._assert_budgets(state)
        self.assertEqual(len(totals), 2, totals)

    def test_break_after_green_then_fix(self):
        # The task's literal shape: build green first, break the
        # app afterwards with a bad edit, then a second loop
        # repairs it green.
        state = self._new_state(draft_habit=HABIT_CORRECT)
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result)
        habit_path = os.path.join(self._app_dir, "habit.py")
        # The bad edit, through the same real file tool.
        broke = self._executor(state)(
            "write_file", {"filepath": habit_path,
                           "content": HABIT_BUGGY})
        self.assertTrue(broke["ok"], broke)
        self.assertIn("today - timedelta(days=1)",
                      Path(habit_path).read_text())
        state2 = self._new_state(draft_habit=HABIT_CORRECT,
                                 phase="run")
        result2 = self._run_loop(state2)
        self.assertEqual(result2.status, "completed", result2)
        self.assertEqual(state2["fix_attempts"], 1)
        self.assertEqual(
            [j["verdict"] for j in state2["judgements"]],
            ["red", "green"])
        self.assertEqual(Path(habit_path).read_text(),
                         HABIT_CORRECT)
        self._assert_budgets(state2)

    def test_stop_rule_halts_after_three_failed_fixes(self):
        # The spec itself is wrong: every fix rewrites streak
        # to the broken-spec version and the run stays red.
        # Three attempts, then halt-and-ask — no fourth fix, no
        # commit, no infinite loop.
        state = self._new_state(draft_habit=HABIT_BUGGY,
                                spec=dict(SPEC_BROKEN))
        result = self._run_loop(state)
        self.assertEqual(result.status, "halted", result)
        self.assertIn("3 fixes", result.reason)
        self.assertIn("asking you", result.reason)
        self.assertEqual(state["fix_attempts"], 3)
        self.assertEqual(
            [j["verdict"] for j in state["judgements"]],
            ["red", "red", "red", "red"])
        runs = [e for e in result.step_results
                if e["name"] == "run_command"
                and e.get("detail", "").startswith("run the tests")]
        self.assertEqual(len(runs), 4)
        fixes = [e for e in result.step_results
                 if (e.get("detail") or "").startswith("fix ")]
        self.assertEqual(len(fixes), 3)
        self.assertFalse(
            Path(os.path.join(self._app_dir, ".git")).exists(),
            "a loop that never went green must not commit")
        self.assertIn("timedelta(days=2)",
                      Path(os.path.join(self._app_dir,
                                       "habit.py")).read_text())

    def test_stop_word_mid_loop_halts(self):
        # "stop", arriving after the first run: the chain halts
        # at its next step boundary — no judge, no fix, no
        # commit, nothing further sent.
        state = self._new_state(draft_habit=HABIT_CORRECT)
        state["stop_after_run"] = True
        result = self._run_loop(state)
        self.assertEqual(result.status, "halted", result)
        self.assertIn("stopped by the user", result.reason)
        self.assertEqual(result.steps_completed, 3)
        self.assertEqual(state["fix_attempts"], 0)
        self.assertEqual(state["judgements"], [])
        self.assertFalse(
            Path(os.path.join(self._app_dir, ".git")).exists())

    def test_timings_meet_the_budget(self):
        state = self._new_state(draft_habit=HABIT_BUGGY)
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result)
        totals = self._assert_budgets(state)
        p50 = statistics.median(totals)
        p95 = _p95(totals)
        # The proof-run record, in the test output as well as
        # the plan: honest headless numbers, labelled as
        # headless — never presented as the Windows numbers.
        print(f"\n[proof 2 headless] {VOICE_COMMAND!r}: "
              f"{len(totals)} iteration(s), totals "
              f"{[f'{t:.0f} ms' for t in totals]}; "
              f"p50 {p50:.0f} ms, p95 {p95:.0f} ms "
              f"(budget 60,000 ms/iteration); full loop "
              f"{state['_wall_ms']:.0f} ms "
              f"(budget 600,000 ms)")


class TestFixLoopHonesty(_BuildLoopMixin, unittest.TestCase):
    def test_funnel_ok_lies_about_a_red_run(self):
        # L1, pinned where it bites the fix loop: the funnel
        # reports ok True for a shell that exits 3, because a
        # non-raising handler return is a "success". The chain
        # never treats ok as green — the judge reads the echoed
        # exit code. This test pins the workaround; fixing L1
        # itself is debug-sweep territory, not this proof.
        result = self._executor(self._new_state(
            draft_habit=HABIT_CORRECT))(
                "run_command",
                {"command": "python3 -c \"import sys; sys.exit(3)\"",
                 "confirm": True,
                 "working_directory": self._app_dir})
        self.assertTrue(result["ok"], result)
        self.assertIn("Exit code 3:", result["result"])
        self.assertEqual(_judge_run_text(
            "Exit code 3:\n(no output)")[0], "halt")
        verdict, _detail = _judge_run_text(
            "Exit code 0:\nVYUK_EXIT:3")
        self.assertEqual(verdict, "red")

    def test_long_output_loses_one_end(self):
        # run_command truncates at ~1500 chars: head mode keeps
        # the exit-code head and loses the failure tail; tail
        # mode keeps the tail and loses the exit-code head.
        # Neither mode gives the chain both — hence the log-file
        # shape (§12, entry 7). Pinned, not worked around.
        state = self._new_state(draft_habit=HABIT_CORRECT)
        executor = self._executor(state)
        command = ("python3 -c \"print('line\\n' * 400)\"; "
                   "echo VYUK_EXIT:$?")
        head = executor("run_command",
                        {"command": command, "confirm": True,
                         "working_directory": self._app_dir})
        self.assertIn("Exit code 0:", head["result"])
        self.assertNotIn("VYUK_EXIT", head["result"])
        tail = executor("run_command",
                        {"command": command, "confirm": True,
                         "tail": True,
                         "working_directory": self._app_dir})
        self.assertIn("VYUK_EXIT", tail["result"])
        self.assertNotIn("Exit code", tail["result"])

    def test_replace_function_surgery(self):
        self.assertEqual(
            _replace_function(HABIT_BUGGY, "streak", _STREAK_CORRECT),
            HABIT_CORRECT)
        self.assertIsNone(
            _replace_function(HABIT_CORRECT, "nope", _STREAK_CORRECT))
        # Replacing the LAST function keeps the file's single
        # trailing newline; replacing a middle one keeps the
        # blank-line spacing around it.
        replaced = _replace_function(
            HABIT_CORRECT, "complete",
            _COMPLETE.replace("store[name].add(day)",
                              "store[name].add(day)  # touched"))
        self.assertIn("# touched", replaced)
        self.assertTrue(replaced.endswith("\n"))
        self.assertNotIn("\n\n\n\n", replaced)

    def test_parse_failure(self):
        log = ("test_streak_counts_today "
               "(test_habit.TestHabitTracker) ... FAIL\n"
               "FAIL: test_streak_counts_today "
               "(test_habit.TestHabitTracker.test_streak_counts_today)\n"
               "AssertionError: 2 != 3\n"
               "FAILED (failures=1)\n")
        parsed = _parse_failure(log)
        self.assertEqual(parsed["failing_tests"],
                         ["test_streak_counts_today"])
        self.assertEqual(parsed["assertion"], "2 != 3")
        self.assertFalse(parsed["syntax_error"])

    def test_unmapped_failure_halts_and_asks(self):
        # A syntax error names no test and no function: the
        # fixer cannot map it, so the chain halts and asks with
        # zero fix attempts — it never guesses an edit.
        state = self._new_state(draft_habit=HABIT_CORRECT,
                                phase="scaffold_app")
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result)
        habit_path = os.path.join(self._app_dir, "habit.py")
        broken = HABIT_CORRECT.replace("    return count",
                                       "    return count +", 1)
        wrote = self._executor(state)(
            "write_file", {"filepath": habit_path,
                           "content": broken})
        self.assertTrue(wrote["ok"], wrote)
        state2 = self._new_state(draft_habit=HABIT_CORRECT,
                                 phase="run")
        result2 = self._run_loop(state2)
        self.assertEqual(result2.status, "halted", result2)
        self.assertIn("can't tell which part", result2.reason)
        self.assertEqual(state2["fix_attempts"], 0)
        self.assertTrue((state2.get("failure") or {}).get(
            "syntax_error"))


class TestLiveChainStoresFailedStep(_BuildLoopMixin, unittest.TestCase):
    def test_live_chain_stores_a_failed_step_result(self):
        # §12 entry 6: a step's result must land in state
        # whether or not it verifies — verification gates
        # whether the chain CONTINUES, not whether the driver
        # can see what happened. A failed run's output is the
        # next iteration's fix input; before the fix the driver
        # got the halt reason but no failure text.
        state = {}

        def builder(s):
            if "ran" not in s:
                s["ran"] = True
                return {"tool": "echo_tool", "args": {},
                        "verify": {"kind": "field_contains",
                                   "field": "result",
                                   "substring": "green"},
                        "store_as": "step_result"}
            return None

        def executor(tool, args):
            return {"ok": True, "result": "the run was red"}

        result = live_chain(builder, executor, state,
                            available_tools=["echo_tool"])
        self.assertEqual(result.status, "halted")
        self.assertIn("step_result", state)
        self.assertEqual(state["step_result"]["result"],
                         "the run was red")
        self.assertEqual(result.steps_completed, 0)
        self.assertTrue(result.step_results)
        self.assertFalse(result.step_results[0]["verified"])


if __name__ == "__main__":
    unittest.main()
