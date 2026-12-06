"""Phase 21 §7 — Terminal / developer workflows.

Four named workflows over run_command + background jobs: run the
tests, git status, build it, what changed. No new workflow
system (a routine IS a named workflow); no arbitrary command
parameter — the workflows are fixed templates, so a command from
screen/file/web content cannot be run (Phase 18 provenance,
plan P-21-7d). Destructive git verbs are not in the named set.
"""

import inspect
import json
import os
import pathlib
import subprocess
import tempfile
import unittest

from core import phase21_tools as p21


class TestSummaries(unittest.TestCase):
    def test_test_output_pass(self):
        out = p21._summarise_test_output(
            "test_a.py ... ok\n47 passed in 1.2s")
        self.assertEqual(out, "47 passed, none failed.")

    def test_test_output_fail_names_failures(self):
        out = p21._summarise_test_output(
            "FAILED test_a.py::test_x - assert 1 == 2\n"
            "FAILED test_b.py::test_y - boom\n"
            "45 passed, 2 failed in 1.2s")
        self.assertIn("45 passed, 2 failed", out)
        self.assertIn("test_a.py::test_x", out)
        self.assertIn("test_b.py::test_y", out)
        self.assertIn("fix-a-bug", out)

    def test_test_output_unparseable_is_honest(self):
        out = p21._summarise_test_output("weird output, no counts")
        self.assertIn("couldn't read a pass/fail count", out)

    def test_git_status_summary(self):
        out = p21._summarise_git_status(
            " M core/a.py\n?? new.py\nA  staged.py\n")
        self.assertIn("3 files changed", out)
        self.assertIn("core/a.py", out)
        self.assertIn("new.py", out)
        self.assertEqual(
            p21._summarise_git_status(""),
            "Working tree clean — nothing changed.")

    def test_what_changed_summary(self):
        out = p21._summarise_what_changed(
            "abc1234 add timers\ndef5678 fix parser\n"
            " core/a.py | 10 +++++-----\n 1 file changed, 5 insertions(+), 5 deletions(-)\n")
        self.assertIn("Recent: abc1234 add timers", out)
        self.assertIn("Uncommitted:", out)

    def test_build_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            self.assertIsNone(p21._discover_build_command(str(root)))
            (root / "package.json").write_text(
                json.dumps({"scripts": {"build": "tsc -p ."}}))
            self.assertEqual(p21._discover_build_command(str(root)),
                             "npm run build")
            (root / "package.json").unlink()
            (root / "Makefile").write_text("build:\n\techo hi\n")
            self.assertEqual(p21._discover_build_command(str(root)),
                             "make build")


class _DevInjected(unittest.TestCase):
    def setUp(self):
        self._saved = dict(p21._PHASE21_INJECT)
        self._saved_data_dir = p21._DATA_DIR
        self._tmp = tempfile.TemporaryDirectory()
        self._data = tempfile.TemporaryDirectory()
        p21._DATA_DIR = pathlib.Path(self._data.name)
        self.repo = pathlib.Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        self.ran = []

    def tearDown(self):
        p21._PHASE21_INJECT.clear()
        p21._PHASE21_INJECT.update(self._saved)
        p21._DATA_DIR = self._saved_data_dir
        self._tmp.cleanup()
        self._data.cleanup()

    def _ok(self, out):
        data = json.loads(out)
        self.assertTrue(data["ok"], out)
        return data


class TestDevWorkflowInjected(_DevInjected):
    def test_first_run_asks_for_the_repo(self):
        out = p21.dev_workflow_handler(workflow="git_status")
        self.assertIn("Which folder is the project",
                      json.loads(out)["message"])

    def test_repo_param_records_and_reuses(self):
        p21._PHASE21_INJECT["run"] = lambda c, cwd: ""
        self._ok(p21.dev_workflow_handler(
            workflow="git_status", repo=str(self.repo)))
        # Second run without the param reuses the recorded repo.
        self._ok(p21.dev_workflow_handler(workflow="git_status"))
        settings = p21._load_dev_settings()
        self.assertEqual(settings["repo"], str(self.repo))

    def test_recorded_repo_that_vanished_is_asked_again(self):
        p21._PHASE21_INJECT["run"] = lambda c, cwd: ""
        self._ok(p21.dev_workflow_handler(
            workflow="git_status", repo=str(self.repo)))
        self.repo.rmdir()
        out = p21.dev_workflow_handler(workflow="git_status")
        self.assertIn("Which folder is the project",
                      json.loads(out)["message"])

    def test_unknown_workflow_refuses(self):
        out = p21.dev_workflow_handler(
            workflow="reset_hard", repo=str(self.repo))
        self.assertIn("isn't one", json.loads(out)["message"])

    def test_no_arbitrary_command_parameter(self):
        # Provenance is structural: the handler takes no `command`
        # parameter, so screen/file/web text cannot become a shell
        # command through this tool (plan P-21-7d).
        params = inspect.signature(p21.dev_workflow_handler).parameters
        self.assertNotIn("command", params)

    def test_git_status_speaks_files(self):
        def _run(command, cwd):
            self.ran.append((command, cwd))
            return " M a.py\n?? b.py\n"

        p21._PHASE21_INJECT["run"] = _run
        data = self._ok(p21.dev_workflow_handler(
            workflow="git_status", repo=str(self.repo)))
        self.assertIn("2 files changed", data["message"])
        self.assertEqual(self.ran[0][0], "git status --short")
        self.assertEqual(self.ran[0][1], str(self.repo))

    def test_run_tests_verdict_from_background_job(self):
        p21._PHASE21_INJECT["bg_start"] = lambda c, cwd: (
            "Started background job job-3: pytest -q\nPoll ...")
        p21._PHASE21_INJECT["bg_wait"] = lambda j, t: (
            "Background job job-3 (pytest -q) finished with exit "
            "code 1.\nFAILED test_a.py::test_x\n45 passed, 1 failed "
            "in 0.5s")
        data = self._ok(p21.dev_workflow_handler(
            workflow="run_tests", repo=str(self.repo)))
        self.assertIn("45 passed, 1 failed", data["message"])
        self.assertIn("test_a.py::test_x", data["message"])

    def test_run_tests_still_running_is_not_a_verdict(self):
        p21._PHASE21_INJECT["bg_start"] = lambda c, cwd: (
            "Started background job job-3: pytest -q\nPoll ...")
        p21._PHASE21_INJECT["bg_wait"] = lambda j, t: (
            "Background job job-3 (pytest -q) is still running "
            "after waiting 120 seconds. Output so far:\n...")
        data = self._ok(p21.dev_workflow_handler(
            workflow="run_tests", repo=str(self.repo)))
        self.assertIn("still running", data["message"])
        self.assertNotIn("passed", data["message"])

    def test_build_asks_then_records(self):
        p21._PHASE21_INJECT["run"] = lambda c, cwd: (
            "build ok" if c == "npm run build" else "unexpected")
        out = p21.dev_workflow_handler(
            workflow="build", repo=str(self.repo))
        self.assertIn("What builds this repo",
                      json.loads(out)["message"])
        data = self._ok(p21.dev_workflow_handler(
            workflow="build", build_command="npm run build"))
        self.assertIn("npm run build", data["message"])
        # Recorded: the next build runs it without asking.
        data = self._ok(p21.dev_workflow_handler(workflow="build"))
        self.assertIn("npm run build", data["message"])

    def test_build_discovers_makefile(self):
        (self.repo / "Makefile").write_text("build:\n\techo built\n")
        p21._PHASE21_INJECT["run"] = lambda c, cwd: "built"
        data = self._ok(p21.dev_workflow_handler(
            workflow="build", repo=str(self.repo)))
        self.assertIn("make build", data["message"])

    def test_what_changed(self):
        def _run(command, cwd):
            if "log" in command:
                return "abc1234 add timers\n"
            return " a.py | 2 +-\n 1 file changed, 1 insertion(+), 1 deletion(-)\n"

        p21._PHASE21_INJECT["run"] = _run
        data = self._ok(p21.dev_workflow_handler(
            workflow="what_changed", repo=str(self.repo)))
        self.assertIn("abc1234 add timers", data["message"])


class TestDevWorkflowRealGit(_DevInjected):
    """The real run_command path against a real temp git repo."""

    def _git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, check=True,
                       capture_output=True, text=True)

    def setUp(self):
        super().setUp()
        self._git("init", "-q")
        self._git("config", "user.email", "t@t.t")
        self._git("config", "user.name", "t")
        (self.repo / "a.py").write_text("x = 1\n")
        self._git("add", "a.py")
        self._git("commit", "-qm", "first commit")

    def test_git_status_real(self):
        (self.repo / "b.py").write_text("y = 2\n")
        data = self._ok(p21.dev_workflow_handler(
            workflow="git_status", repo=str(self.repo)))
        self.assertIn("b.py", data["message"])

    def test_what_changed_real(self):
        (self.repo / "a.py").write_text("x = 2\n")
        data = self._ok(p21.dev_workflow_handler(
            workflow="what_changed", repo=str(self.repo)))
        self.assertIn("first commit", data["message"])
        self.assertIn("Uncommitted:", data["message"])

    def test_run_tests_real_via_pytest_shim(self):
        # A `pytest` shim on PATH exercises the real background-job
        # path end to end (system python has no pytest).
        shim = pathlib.Path(self._tmp.name) / "bin"
        shim.mkdir()
        script = shim / "pytest"
        script.write_text(
            "#!/bin/sh\n"
            "echo 'FAILED test_a.py::test_x - assert 1 == 2'\n"
            "echo '1 passed, 1 failed in 0.1s'\n")
        script.chmod(0o755)
        (self.repo / "test_a.py").write_text("def test_x(): pass\n")
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = str(shim) + os.pathsep + old_path
        try:
            data = self._ok(p21.dev_workflow_handler(
                workflow="run_tests", repo=str(self.repo),
                timeout_s=30))
        finally:
            os.environ["PATH"] = old_path
        self.assertIn("1 passed, 1 failed", data["message"])
        self.assertIn("test_a.py::test_x", data["message"])


if __name__ == "__main__":
    unittest.main()
