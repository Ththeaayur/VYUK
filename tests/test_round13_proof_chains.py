import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.brain import proof_chains as pc


def write_stl(path, height=150.0):
    vertices = [(0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0),
                (0, 0, height), (100, 0, height),
                (100, 100, height), (0, 100, height)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7)]
    with open(path, "wb") as handle:
        handle.write(b"\0" * 80)
        handle.write(struct.pack("<I", len(faces)))
        for a, b, c in faces:
            handle.write(struct.pack(
                "<12fH", 0, 0, 0, *vertices[a], *vertices[b],
                *vertices[c], 0))


def write_wav(path, seconds=1, width=2, silent=False):
    rate = 8000
    frames = int(rate * seconds)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(width)
        wav.setframerate(rate)
        if width == 1:
            data = bytes([128 if silent else 200] * frames)
        elif width == 2:
            value = 0 if silent else 1000
            data = struct.pack(f"<{frames}h", *([value] * frames))
        else:
            value = 0 if silent else 100000
            data = b"".join(value.to_bytes(3, "little", signed=True)
                            for _ in range(frames))
        wav.writeframes(data)


class MockDesktop:
    def __init__(self, work):
        self.work = Path(work)
        self.calls = []
        self.fail_tool = None
        self.wrong = None

    def __call__(self, tool, args):
        self.calls.append((tool, dict(args)))
        if tool == self.fail_tool:
            return {"ok": False, "result": None,
                    "error": "mocked desktop refused the step"}
        if tool == "write_file":
            path = Path(args["filepath"])
            path.parent.mkdir(parents=True, exist_ok=True)
            content = args["content"]
            if self.wrong == "write_file":
                content = "wrong content [S1] https://x.test/a [S2] notes.md"
            path.write_text(content, encoding="utf-8")
            return {"ok": True, "result": "wrote"}
        if tool == "run_command":
            command = args["command"]
            if "fusion" in command:
                write_stl(self.work / "part.stl",
                          15.0 if self.wrong == "stl" else 150.0)
                (self.work / "fusion.log").write_text(
                    "VYUK_EXIT:0\n", encoding="utf-8")
            elif "slice" in command:
                (self.work / "part.gcode").write_text(
                    "G1 Z0.2\nG1 Z0.4\n", encoding="utf-8")
                (self.work / "slice.log").write_text(
                    "VYUK_EXIT:0\n", encoding="utf-8")
            elif "import" in command:
                (self.work / "resolve_import.log").write_text(
                    "VYUK_EXIT:0\n", encoding="utf-8")
            elif "export" in command:
                (self.work / "export.mp4").write_bytes(b"video")
                (self.work / "export_duration.txt").write_text(
                    "99.0" if self.wrong == "export" else "30.0",
                    encoding="utf-8")
                (self.work / "resolve_export.log").write_text(
                    "VYUK_EXIT:0\n", encoding="utf-8")
            elif "lmms" in command:
                (self.work / "lmms.log").write_text(
                    "VYUK_EXIT:0\n", encoding="utf-8")
            return {"ok": True, "result": "Exit code 0:\ndone"}
        if tool in ("video_cut_timeline", "video_silence_cut"):
            job = Path(args["job_dir"])
            job.mkdir(parents=True, exist_ok=True)
            name = args.get("name") or "silence-cut"
            total = 10 if self.wrong == "otio" else 30
            timeline = {"tracks": [{"children": [
                {"source_range": {"duration_time": {
                    "value": total * 30, "rate": 30}}}]}]}
            (job / f"{name}.otio").write_text(
                json.dumps(timeline), encoding="utf-8")
            return {"ok": True, "result": "timeline"}
        if tool == "transcribe_video":
            return {"ok": True, "result": json.dumps({"segments": [
                {"start": 0.0, "end": 30.0, "text": "hello"}]})}
        if tool == "generate_beat":
            write_wav(args["output"], seconds=8,
                      silent=self.wrong == "wav")
            return {"ok": True, "result": "rendered"}
        if tool == "sync_folder":
            source = Path(args["source"])
            destination = Path(args["destination"])
            if destination.exists():
                shutil.rmtree(destination)
            shutil.copytree(source, destination)
            if self.wrong == "sync":
                target = next(destination.rglob("*.txt"))
                target.write_text("wrong", encoding="utf-8")
            return {"ok": True, "result": "copied"}
        return {"ok": True, "result": "ok"}


class ChainCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = Path(self._tmp.name)
        self.desktop = MockDesktop(self.work)

    def tearDown(self):
        self._tmp.cleanup()

    def research_inputs(self):
        return {
            "topic": "Quota",
            "sources": [
                {"kind": "web", "locator": "https://x.test/a",
                 "text": "alpha"},
                {"kind": "file", "locator": "notes.md",
                 "text": "beta"}],
            "claims": [
                {"text": "Alpha holds", "source_ids": ["S1"]},
                {"text": "Beta holds", "source_ids": ["S2"]}],
            "output_path": str(self.work / "doc.md")}

    def fusion_inputs(self):
        return {
            "work_dir": str(self.work), "script_name": "part.py",
            "script": "build(150)", "stl_name": "part.stl",
            "spec_height_mm": 150,
            "fusion_command": "fusion part.py",
            "fixed_script": "build(150)",
            "slice_command": "slice part.stl",
            "gcode_name": "part.gcode"}

    def video_inputs(self):
        clip = self.work / "clip.mp4"
        clip.write_bytes(b"clip")
        return {
            "work_dir": str(self.work),
            "clip_paths": [str(clip)],
            "timeline_name": "cut",
            "keep_ranges": json.dumps(
                [{"source": str(clip), "start": 0, "end": 30}]),
            "job_dir": str(self.work / "job"),
            "target_seconds": 30,
            "resolve_import_command": "resolve import",
            "resolve_export_command": "resolve export",
            "export_path": str(self.work / "export.mp4"),
            "export_duration_path": str(
                self.work / "export_duration.txt")}

    def daw_inputs(self):
        return {
            "work_dir": str(self.work),
            "plan": {"bpm": 92, "notes": [
                {"pitch": 60, "start": 0, "duration": 1,
                 "layer": "melody", "velocity": 90}]},
            "project_xml": "<lmms-project/>",
            "style": "lofi", "bpm": 92, "seconds": 8,
            "output_wav": str(self.work / "beat.wav"),
            "lmms_command": "lmms beat.mmp"}

    def migration_inputs(self, folders=("Documents", "Pictures")):
        old = self.work / "old"
        new = self.work / "new"
        for folder in folders:
            base = old / folder
            base.mkdir(parents=True, exist_ok=True)
            (base / "a.txt").write_text(folder, encoding="utf-8")
            (base / "empty").mkdir(exist_ok=True)
        new.mkdir(exist_ok=True)
        return {"old_root": str(old), "new_root": str(new),
                "folders": list(folders), "run_id": "mig-1"}


class TestChainsComplete(ChainCase):
    def test_research_chain_completes_with_latency(self):
        result = pc.run_proof_chain(
            "research", self.research_inputs(),
            executor=self.desktop)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["steps_completed"], 4)
        self.assertGreaterEqual(result["latency_ms"], 0)
        self.assertTrue(result["profile_log"])
        self.assertTrue(all(entry["ms"] >= 0
                            for entry in result["step_results"]))

    def test_fusion_chain_completes(self):
        result = pc.run_proof_chain(
            "fusion", self.fusion_inputs(), executor=self.desktop)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["steps_completed"], 7)

    def test_video_chain_completes_both_legs(self):
        result = pc.run_proof_chain(
            "video_edit", self.video_inputs(),
            executor=self.desktop)
        self.assertEqual(result["status"], "completed", result)
        inputs = self.video_inputs()
        del inputs["keep_ranges"]
        inputs["video_path"] = inputs["clip_paths"][0]
        desktop = MockDesktop(self.work)
        result = pc.run_proof_chain(
            "video_edit", inputs, executor=desktop)
        self.assertEqual(result["status"], "completed", result)

    def test_daw_chain_completes(self):
        result = pc.run_proof_chain(
            "daw", self.daw_inputs(), executor=self.desktop)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["steps_completed"], 7)

    def test_migration_chain_completes_and_ledger_reread(self):
        inputs = self.migration_inputs()
        result = pc.run_proof_chain(
            "migration", inputs, executor=self.desktop)
        self.assertEqual(result["status"], "completed", result)
        ledger = json.loads(
            (Path(inputs["new_root"]) / "migrations" / "mig-1.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(ledger["files"], 2)
        self.assertTrue(
            (Path(inputs["new_root"]) / "Documents" / "empty")
            .is_dir())

    def test_migration_many_folders_not_step_bound(self):
        folders = [f"Folder{i:02d}" for i in range(40)]
        inputs = self.migration_inputs(folders)
        result = pc.run_proof_chain(
            "migration", inputs, executor=self.desktop)
        self.assertEqual(result["status"], "completed", result)


class TestStepFailureHalts(ChainCase):
    def test_tool_failure_halts_with_exact_reason(self):
        self.desktop.fail_tool = "run_command"
        result = pc.run_proof_chain(
            "fusion", self.fusion_inputs(), executor=self.desktop)
        self.assertEqual(result["status"], "halted")
        self.assertIn("mocked desktop refused the step",
                      result["reason"])
        self.assertIn("step 2", result["reason"])
        self.assertFalse((self.work / "part.gcode").exists())

    def test_missing_inputs_refused_before_any_step(self):
        with self.assertRaises(ValueError) as caught:
            pc.run_proof_chain("fusion", {}, executor=self.desktop)
        self.assertIn("missing required inputs", str(caught.exception))
        self.assertEqual(self.desktop.calls, [])

    def test_unresolved_placeholder_refused_before_any_step(self):
        inputs = self.fusion_inputs()
        inputs["work_dir"] = "{work_dir}"
        with self.assertRaises(ValueError):
            pc.run_proof_chain("fusion", inputs,
                               executor=self.desktop)
        self.assertEqual(self.desktop.calls, [])

    def test_path_traversal_names_refused(self):
        inputs = self.migration_inputs()
        inputs["run_id"] = "../escape"
        with self.assertRaises(ValueError):
            pc.run_proof_chain("migration", inputs,
                               executor=self.desktop)
        self.assertEqual(self.desktop.calls, [])


class TestVerifyCatchesWrongResult(ChainCase):
    def test_fabricated_writeup_caught(self):
        self.desktop.wrong = "write_file"
        result = pc.run_proof_chain(
            "research", self.research_inputs(),
            executor=self.desktop)
        self.assertEqual(result["status"], "halted")
        self.assertIn("not the document the ledger rendered",
                      result["reason"])

    def test_wrong_stl_height_loops_then_asks(self):
        self.desktop.wrong = "stl"
        result = pc.run_proof_chain(
            "fusion", self.fusion_inputs(), executor=self.desktop)
        self.assertEqual(result["status"], "halted")
        self.assertIn("wrong size", result["reason"])
        self.assertFalse((self.work / "part.gcode").exists())

    def test_stale_fusion_artifacts_do_not_pass(self):
        write_stl(self.work / "part.stl")
        (self.work / "fusion.log").write_text(
            "VYUK_EXIT:0\n", encoding="utf-8")
        (self.work / "slice.log").write_text(
            "VYUK_EXIT:0\n", encoding="utf-8")
        (self.work / "part.gcode").write_text(
            "G1 Z0.2\n", encoding="utf-8")
        result = pc.run_proof_chain(
            "fusion", self.fusion_inputs(),
            executor=lambda tool, args: {"ok": True,
                                         "result": "ok"})
        self.assertEqual(result["status"], "halted")
        self.assertIn("stale artifact", result["reason"])

    def test_appended_log_last_exit_wins(self):
        log = self.work / "fusion.log"
        log.write_text("VYUK_EXIT:0\nnew run\nVYUK_EXIT:-1\n",
                       encoding="utf-8")
        state = {"_chain_started_wall": time.time() - 60}
        reads = pc.proof_chain_reads(state, {})
        outcome = reads["read_log_exit"]({"log_path": str(log)})
        self.assertEqual(outcome, {"ok": True, "exit": -1})

    def test_wrong_otio_and_export_caught(self):
        self.desktop.wrong = "otio"
        result = pc.run_proof_chain(
            "video_edit", self.video_inputs(),
            executor=self.desktop)
        self.assertEqual(result["status"], "halted")
        self.assertIn("timeline is 10.0 s", result["reason"])
        self.desktop = MockDesktop(self.work)
        self.desktop.wrong = "export"
        result = pc.run_proof_chain(
            "video_edit", self.video_inputs(),
            executor=self.desktop)
        self.assertEqual(result["status"], "halted")
        self.assertIn("export is 99.0 s", result["reason"])

    def test_silent_wav_caught(self):
        self.desktop.wrong = "wav"
        result = pc.run_proof_chain(
            "daw", self.daw_inputs(), executor=self.desktop)
        self.assertEqual(result["status"], "halted")
        self.assertIn("WAV is silent", result["reason"])

    def test_wrong_migration_copy_and_extra_file_caught(self):
        inputs = self.migration_inputs()
        self.desktop.wrong = "sync"
        result = pc.run_proof_chain(
            "migration", inputs, executor=self.desktop)
        self.assertEqual(result["status"], "halted")
        self.assertIn("differs from the original", result["reason"])
        self.assertFalse(
            (Path(inputs["new_root"]) / "migrations").exists())

    def test_migration_verify_windows_shaped_keys(self):
        inputs = self.migration_inputs(("Documents",))
        new = Path(inputs["new_root"])
        destination = new / "Documents"
        destination.mkdir(parents=True)
        (destination / "a.txt").write_text("wrong", encoding="utf-8")
        state = {"old_root": inputs["old_root"],
                 "new_root": inputs["new_root"],
                 "folder": {"folder": "Documents"}}
        context = {"inventory": {"Documents\\a.txt": "0" * 64},
                   "inventory_dirs": {"Documents"}}
        reads = pc.proof_chain_reads(state, context)
        outcome = reads["verify_folder"]({})
        self.assertFalse(outcome["ok"])
        self.assertEqual(outcome["files"], 1)


class TestStopMidChain(ChainCase):
    def test_stop_after_two_tools_runs_nothing_further(self):
        calls = []

        def counting(tool, args):
            calls.append(tool)
            return self.desktop(tool, args)

        result = pc.run_proof_chain(
            "daw", self.daw_inputs(), executor=counting,
            stop_check=lambda: len(calls) >= 2)
        self.assertEqual(result["status"], "halted")
        self.assertIn("stopped by the user", result["reason"])
        self.assertEqual(len(calls), 2)
        self.assertFalse((self.work / "beat.wav").exists())

    def test_stop_before_migration_ledger(self):
        inputs = self.migration_inputs()
        calls = []

        def counting(tool, args):
            calls.append(tool)
            return self.desktop(tool, args)

        result = pc.run_proof_chain(
            "migration", inputs, executor=counting,
            stop_check=lambda: "sync_folder" in calls)
        self.assertEqual(result["status"], "halted")
        self.assertFalse(
            (Path(inputs["new_root"]) / "migrations").exists())


class TestBugfixChain(ChainCase):
    def make_repo(self):
        repo = self.work / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        (repo / "calc.py").write_text(
            "def add(a, b):\n    return a + b + 1\n",
            encoding="utf-8")
        (repo / "test_calc.py").write_text(
            "import unittest\nfrom calc import add\n"
            "class TestCalc(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(add(1, 1), 2)\n",
            encoding="utf-8")
        subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t",
             "add", "."], cwd=repo, check=True)
        subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t",
             "commit", "-qm", "bug"], cwd=repo, check=True)
        return repo

    def test_bugfix_chain_completes(self):
        repo = self.make_repo()
        result = pc.run_proof_chain("bugfix", {
            "test": "test_calc.py::TestCalc::test_add",
            "repo_path": str(repo), "test_file": "test_calc.py",
            "suspect_files": ["calc.py"],
            "fixed_path": str(repo / "calc.py"),
            "fixed_content": "def add(a, b):\n    return a + b\n"},
            executor=self.desktop)
        self.assertEqual(result["status"], "completed", result)

    def test_bugfix_may_not_edit_the_test(self):
        repo = self.make_repo()
        with self.assertRaises(ValueError):
            pc.run_proof_chain("bugfix", {
                "test": "test_calc.py::TestCalc::test_add",
                "repo_path": str(repo), "test_file": "test_calc.py",
                "suspect_files": ["test_calc.py"],
                "fixed_path": str(repo / "test_calc.py"),
                "fixed_content": "pass\n"}, executor=self.desktop)
        self.assertEqual(self.desktop.calls, [])

    def test_untracked_helper_breaks_minimality(self):
        repo = self.make_repo()
        (repo / "helper.py").write_text("X = 1\n", encoding="utf-8")
        (repo / "calc.py").write_text(
            "def add(a, b):\n    return a + b\n", encoding="utf-8")
        outcome = pc.verify_test_fix(
            "test_calc.py::TestCalc::test_add", str(repo),
            "test_calc.py", ["calc.py"],
            ["test_calc.py::TestCalc::test_add"])
        self.assertFalse(outcome["ok"])
        self.assertIn("helper.py", outcome["offending_files"])


class TestConfirmGateInsideChain(ChainCase):
    def test_denying_inner_step_halts_chain(self):
        import core.confirm_gate as confirm_gate
        from core.funnel.tools_handlers import reset_tool_budget
        from core.funnel.tools_registry import tools
        reset_tool_budget()
        seen = []

        def handler(name, summary, *rest):
            seen.append(name)
            return name == "run_proof_chain"

        confirm_gate.register_handler(handler)
        try:
            payload = tools.execute("run_proof_chain", {
                "chain": "daw", "inputs": self.daw_inputs()})
        finally:
            confirm_gate.clear_handler()
            reset_tool_budget()
        speech = payload.get("result") or payload.get("message") or ""
        self.assertIn("stopped", speech)
        self.assertIn("run_proof_chain", seen)
        self.assertIn("write_file", seen)
        self.assertFalse((self.work / "beat.wav").exists())


class TestProofToolGuards(ChainCase):
    def test_amounts_agree_rejects_non_finite(self):
        trail = pc.new_booking_trail({"what": "flight"}, "job")
        pc.record_confirm(trail, "r1", float("nan"), "Airline",
                          "yes", "now")
        trail["pay_page_total"] = float("nan")
        problems = pc.amounts_agree(trail)
        self.assertTrue(any("not a finite" in p for p in problems))

    def test_verify_workbook_rejects_nan_engine_value(self):
        model = pc.build_budget_model(["Jan"], [100], [40])
        problems = pc.verify_workbook(
            "unused.xlsx", model,
            {"total_income": float("nan"), "total_outgoings": 40,
             "closing_balance": 60})
        self.assertTrue(any("not a finite" in p for p in problems))

    def test_wav_peak_sample_widths(self):
        for width in (1, 3):
            path = self.work / f"w{width}.wav"
            write_wav(path, seconds=1, width=width)
            state = {"output_wav": str(path), "seconds": 1,
                     "bpm": 92}
            reads = pc.proof_chain_reads(state, {})
            outcome = reads["verify_wav"]({})
            self.assertTrue(outcome["ok"], outcome)
            self.assertGreater(outcome["peak"], 0)


if __name__ == "__main__":
    unittest.main()
