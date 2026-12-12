import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import loopback as lb
from core.brain import proof_chains as pc

TREE = Path(__file__).resolve().parents[1]


def _run_main(argv):
    return subprocess.run(
        [sys.executable, str(TREE / "main.py"), *argv],
        capture_output=True, text=True, timeout=60, cwd=str(TREE))


class TestMainLoopbackDispatch(unittest.TestCase):
    def test_probe_form_answers_not_gui(self):
        proc = _run_main(["-m", "core.loopback_worker", "probe"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        report = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertIn("pyaudiowpatch_available", report)
        self.assertFalse(report["sounddevice_in_process"])

    def test_capture_form_refuses_as_worker_not_gui(self):
        proc = _run_main(["-m", "core.loopback_worker", "capture",
                          "--device", "default", "--seconds", "1"])
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        line = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(line["type"], "error")
        self.assertIn("pyaudiowpatch is not available", line["reason"])

    def test_voice_assistant_form_answers(self):
        proc = _run_main(
            ["-m", "voice_assistant.core.loopback_worker", "probe"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        report = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertIn("pyaudiowpatch_available", report)


class TestLoopbackFallback(unittest.TestCase):
    def tearDown(self):
        lb.reset_worker_command()

    def _worker_script(self, body):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        script = Path(tmp.name) / "fake_worker.py"
        script.write_text(body, encoding="utf-8")
        return [sys.executable, str(script)]

    def test_hello_timeout_falls_back_to_next_rung(self):
        lb.set_worker_command(
            self._worker_script("import time\ntime.sleep(30)\n"))
        with mock.patch.object(lb, "_WORKER_FIRST_LINE_TIMEOUT_S", 0.5):
            ok, reason = lb.LoopbackCapture().start(device="default")
        self.assertFalse(ok)
        self.assertIn("pyaudiowpatch-subprocess:", reason)
        self.assertIn("did not answer", reason)
        self.assertIn("sounddevice-wasapi-default:", reason)

    def test_spawn_failure_falls_back_to_next_rung(self):
        lb.set_worker_command(["/nonexistent/vyuk-fake-worker"])
        ok, reason = lb.LoopbackCapture().start(device="default")
        self.assertFalse(ok)
        self.assertIn("could not spawn the loopback worker", reason)
        self.assertIn("sounddevice-wasapi-default:", reason)

    def test_device_refusal_does_not_fall_back(self):
        body = (
            "import json\n"
            "print(json.dumps({'type': 'error', 'reason': "
            "\"no loopback device named 'nope' "
            "(loopback devices: Speakers)\"}), flush=True)\n")
        lb.set_worker_command(self._worker_script(body))
        ok, reason = lb.LoopbackCapture().start(device="nope")
        self.assertFalse(ok)
        self.assertIn("no loopback device named 'nope'", reason)
        self.assertNotIn("sounddevice-wasapi-default:", reason)


class TestProofChainFrozenGuard(unittest.TestCase):
    def _frozen_layout(self, bundled_relpath=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        exe = root / "vyuk.exe"
        exe.write_bytes(b"")
        bundled = None
        if bundled_relpath is not None:
            bundled = root / bundled_relpath
            bundled.parent.mkdir(parents=True)
            bundled.write_bytes(b"")
        return exe, bundled

    def test_source_tree_keeps_sys_executable(self):
        with mock.patch.object(sys, "frozen", False, create=True):
            self.assertEqual(pc._test_interpreter(), sys.executable)

    def test_frozen_without_bundled_python_refuses_honestly(self):
        exe, _bundled = self._frozen_layout()
        with tempfile.TemporaryDirectory() as repo:
            with mock.patch.object(sys, "frozen", True, create=True), \
                    mock.patch.object(sys, "executable", str(exe)), \
                    mock.patch.object(
                        pc, "_run_capture",
                        side_effect=AssertionError("must not spawn")):
                reproduced = pc.reproduce_test("test_x.TestX.test_y", repo)
                verified = pc.verify_test_fix("test_x.TestX.test_y", repo)
        for outcome in (reproduced, verified):
            self.assertFalse(outcome["ok"])
            self.assertIn("no bundled Python", outcome["reason"])
            outcome["reason"].encode("ascii")

    def test_bundled_python_selected_from_internal(self):
        exe, bundled = self._frozen_layout(
            Path("_internal") / "python" / "python.exe")
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", str(exe)):
            self.assertEqual(pc.bundled_python_path(), bundled.resolve())
            self.assertEqual(pc._test_interpreter(), str(bundled.resolve()))

    def test_bundled_python_selected_from_app_root(self):
        exe, bundled = self._frozen_layout(
            Path("python") / "python.exe")
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", str(exe)):
            self.assertEqual(pc.bundled_python_path(), bundled.resolve())

    def test_bundled_interpreter_runs_unittest_proof(self):
        exe, bundled = self._frozen_layout(
            Path("_internal") / "python" / "python.exe")
        bundled.unlink()
        bundled.symlink_to(sys.executable)
        with tempfile.TemporaryDirectory() as repo:
            Path(repo, "test_calc.py").write_text(
                "import unittest\n\n\n"
                "class TestCalc(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(1 + 1, 3)\n",
                encoding="utf-8")
            with mock.patch.object(sys, "frozen", True, create=True), \
                    mock.patch.object(sys, "executable", str(exe)):
                outcome = pc.reproduce_test(
                    "test_calc.TestCalc.test_add", repo)
        self.assertTrue(outcome["ok"], outcome)
        self.assertEqual(outcome["runner"], "unittest")
        self.assertEqual(outcome["test"], "test_calc.TestCalc.test_add")

    def test_run_capture_strips_python_env_for_bundled(self):
        fake = mock.Mock(returncode=0, stdout="out", stderr="")
        env = dict(os.environ, PYTHONHOME="/nope", PYTHONPATH="/nope")
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(pc.subprocess, "run",
                                  return_value=fake) as run:
            pc._run_capture(["/app/_internal/python/python.exe",
                             "-m", "unittest", "test_x"], ".")
        passed_env = run.call_args.kwargs["env"]
        self.assertNotIn("PYTHONHOME", passed_env)
        self.assertNotIn("PYTHONPATH", passed_env)

    def test_run_capture_keeps_env_for_source_interpreter(self):
        fake = mock.Mock(returncode=0, stdout="out", stderr="")
        with mock.patch.object(pc.subprocess, "run",
                               return_value=fake) as run:
            pc._run_capture([sys.executable, "-m", "unittest", "test_x"],
                            ".")
        self.assertNotIn("env", run.call_args.kwargs)


class TestBundledPythonStaging(unittest.TestCase):
    def test_manifest_lists_bundled_python_pending_staging(self):
        manifest = json.loads(
            (TREE / "installer" / "runtime_manifest.json").read_text(
                encoding="utf-8"))
        by_path = {entry["path"]: entry for entry in manifest["entries"]}
        for path in ("_internal/python/python.exe",
                     "_internal/python/python312.dll",
                     "_internal/python/python312.zip",
                     "_internal/python/LICENSE.txt"):
            self.assertIn(path, by_path)
            self.assertEqual(by_path[path]["status"], "pending-staging")
            self.assertEqual(by_path[path]["verify"], "exists")

    def test_spec_stages_bundled_python_under_internal(self):
        spec = (TREE / "installer" / "vyuk.spec").read_text(
            encoding="utf-8")
        self.assertIn("_bundled_python_datas()", spec)
        self.assertIn('"assets", "python"', spec)
        self.assertIn('return [(python_dir, "python")]', spec)
        self.assertIn("VYUK_REQUIRE_BUNDLED_PYTHON", spec)

    def test_iss_ships_internal_recursively(self):
        iss = (TREE / "installer" / "vyuk.iss").read_text(
            encoding="utf-8")
        self.assertIn(
            'Source: "..\\dist\\vyuk\\_internal\\*"; '
            'DestDir: "{app}\\_internal"; '
            "Flags: ignoreversion recursesubdirs createallsubdirs",
            iss)


if __name__ == "__main__":
    unittest.main()
