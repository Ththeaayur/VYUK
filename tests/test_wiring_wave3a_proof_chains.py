"""Wave 3a (wiring fix pass) — the voice-path proofs for W-09, W-10,
W-11, W-12 and W-35.

Every test drives the real funnel (tools.execute), the way a voice
command does: no handler is called directly, no injectable is
passed at the funnel boundary. The only fakes are the seams the
production code already owns — the approving confirm handler
standing in for the human confirm, and the app commands the
brain supplies to the chains (see below).

What is REAL in each proof:
* W-09: the ledger functions, the validation, the rendered
  document (re-read from disk), and the [Sn] trace check.
* W-10: the .xlsx (openpyxl), the formula strings re-read from
  the file, and a REAL calc engine (LibreOffice headless recalc)
  computing the totals.
* W-11: a real scratch git repo with a real failing unittest,
  reproduced for real, fixed for real through the funnel, and
  verified for real (diff + neighbour suite).
* W-12: the real trail functions; the amounts are checked, and a
  mismatch halts.
* W-35: the live_chain profiles themselves, the real funnel tools
  they step through (write_file, run_command, sync_folder,
  video_cut_timeline, generate_beat), and the reads that re-read
  each artifact from disk (STL bounds, OTIO, WAV, hashes).

What is INPUT DATA (standing in for the brain / the app, labelled
where it is used): the Fusion script the brain drafts (a real
Python script that writes a real STL — the chain runs it for
real); the slicer command (a real command that reads the real STL
and writes real G-code — not PrusaSlicer); the video clips
(placeholder files, durations supplied as inputs — not real
footage); the Resolve import/export commands (real shell commands
that verify the real OTIO / write the real export — not Resolve,
which is not installed in this lab); the LMMS project XML (the
brain's composition) and the LMMS open command (a real command
verifying the files exist — not LMMS itself). The transcribe step
of the video chain is W-80's, not this file's: the keep_ranges
come from test-supplied segments standing in for the transcript.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core.confirm_gate as confirm_gate  # noqa: E402
from core.funnel.tools_handlers import reset_tool_budget  # noqa: E402
from core.funnel.tools_registry import tools  # noqa: E402


def setUpModule():  # noqa: N802 -- unittest module hook
    reset_tool_budget()


def tearDownModule():  # noqa: N802 -- unittest module hook
    reset_tool_budget()


def _call(name, args, approve=True):
    """One funnel call, the way a voice command makes it."""
    confirm_gate.clear_handler()
    if approve:
        confirm_gate.register_handler(lambda *a: True)
    try:
        return tools.execute(name, dict(args))
    finally:
        confirm_gate.clear_handler()


def _result(payload):
    assert payload.get("status") == "success", payload
    return payload.get("result") or ""


def _git(*argv, cwd):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    *argv], cwd=str(cwd), check=True,
                   capture_output=True, text=True)


# ---------------------------------------------------------------------------
# W-09 — "Research X and write it up"
# ---------------------------------------------------------------------------

RESEARCH_SOURCES = [
    {"kind": "web", "locator": "https://example.test/quota",
     "text": "free tier is 250 requests a day"},
    {"kind": "file", "locator": "notes/quota.md",
     "text": "our usage is about 40 a day"},
]
RESEARCH_CLAIMS = [
    {"text": "The free tier allows 250 requests a day",
     "source_ids": ["S1"]},
    {"text": "Our usage is about 40 a day, well under the tier",
     "source_ids": ["S2"]},
]


class TestVoiceResearchWriteup(unittest.TestCase):
    """W-09: the write-up's [Sn] markers trace to ledger sources."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_voice_writes_sourced_writeup(self):
        out = self.work / "quota.md"
        speech = _result(_call("research_writeup", {
            "topic": "Quota", "sources": RESEARCH_SOURCES,
            "claims": RESEARCH_CLAIMS, "output_path": str(out)}))
        self.assertIn("Wrote the write-up", speech)
        self.assertIn("2 claims", speech)
        self.assertIn("2 sources", speech)
        text = out.read_text(encoding="utf-8")
        self.assertIn("[S1]", text)
        self.assertIn("[S2]", text)
        self.assertIn("https://example.test/quota", text)
        self.assertIn("notes/quota.md", text)
        # Every marker in the claims section traces to the Sources
        # section: the ledger generated the markers, not the brain.
        sources_section = text.split("## Sources", 1)[1]
        for marker in ("[S1]", "[S2]"):
            self.assertIn(marker, sources_section)

    def test_voice_refuses_a_claim_citing_no_source(self):
        out = self.work / "bad.md"
        speech = _result(_call("research_writeup", {
            "topic": "Quota", "sources": RESEARCH_SOURCES,
            "claims": [{"text": "A claim from nowhere",
                        "source_ids": ["S99"]}],
            "output_path": str(out)}))
        self.assertIn("stopped", speech)
        self.assertFalse(out.exists(),
                         "a write-up whose citations do not trace "
                         "must never be written")


# ---------------------------------------------------------------------------
# W-10 — "Make a budget spreadsheet"
# ---------------------------------------------------------------------------

class TestVoiceSpreadsheet(unittest.TestCase):
    """W-10: a real .xlsx with formulas that compute."""

    MONTHS = [f"2026-{m:02d}" for m in range(1, 13)]
    INCOME = [3000] * 12
    OUTGOINGS = [2100, 2200, 2000, 2300, 2100, 2400,
                 2200, 2100, 2000, 2300, 2500, 2600]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_voice_writes_workbook_verified_by_engine(self):
        path = self.work / "budget.xlsx"
        speech = _result(_call("write_spreadsheet", {
            "path": str(path), "months": self.MONTHS,
            "income": self.INCOME, "outgoings": self.OUTGOINGS}))
        self.assertIn("verified: a real calc engine computed the same "
                      "totals", speech)
        self.assertIn("36000", speech)  # total income
        self.assertIn(str(sum(self.OUTGOINGS)), speech)
        self.assertTrue(path.exists() and path.stat().st_size > 0)
        from openpyxl import load_workbook
        wb = load_workbook(str(path))
        ws = wb["Budget"]
        # Formula strings re-read from the file.
        self.assertEqual(ws["B14"].value, "=SUM(B2:B13)")
        self.assertEqual(ws["C14"].value, "=SUM(C2:C13)")
        # The closing balance is the LAST running balance — not the
        # sum of the running-balance column (the old formula
        # double-counted; a real engine exposed it).
        self.assertEqual(ws["D14"].value, "=D13")
        self.assertEqual(ws["D2"].value, "=B2-C2")
        series = ws._charts[0].series
        self.assertEqual(len(series), 1)
        self.assertEqual(str(series[0].val.numRef.f),
                         "'Budget'!$C$2:$C$13")


# ---------------------------------------------------------------------------
# W-11 — "Fix the failing test in this repo"
# ---------------------------------------------------------------------------

CALC_BUGGY = '''def add(a, b):
    return a + b + 1


def sub(a, b):
    return a - b
'''

CALC_FIXED = '''def add(a, b):
    return a + b


def sub(a, b):
    return a - b
'''

TEST_CALC = '''import unittest

from calc import add, sub


class TestCalc(unittest.TestCase):
    def test_add(self):
        self.assertEqual(add(1, 1), 2)

    def test_sub(self):
        self.assertEqual(sub(5, 3), 2)
'''


class TestVoiceBugfixGates(unittest.TestCase):
    """W-11: reproduce-first, minimal diff, neighbours compared."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        _git("init", cwd=self.repo)
        (self.repo / "calc.py").write_text(CALC_BUGGY, encoding="utf-8")
        (self.repo / "test_calc.py").write_text(TEST_CALC,
                                                encoding="utf-8")
        _git("add", "calc.py", "test_calc.py", cwd=self.repo)
        _git("commit", "-m", "buggy calc", cwd=self.repo)

    def tearDown(self):
        self._tmp.cleanup()

    def test_voice_reproduces_then_fixes_then_verifies(self):
        speech = _result(_call("fix_failing_test", {
            "action": "reproduce",
            "test": "test_calc.py::TestCalc::test_add",
            "repo_path": str(self.repo),
            "test_file": "test_calc.py"}))
        self.assertIn("Reproduced", speech)
        # Merge to main #3 (2026-12-06): the reproduce id follows the
        # runner — pytest runs here, so the id is the pytest form
        # (test_calc.py::TestCalc::test_add), not the dotted
        # unittest form. The chain assertion below already expected
        # the pytest form; the dotted expectation was stale from
        # the test's first writing and never passed in this cell.
        self.assertIn("test_calc.py::TestCalc::test_add", speech)
        self.assertIn("Neighbour suite failures before the fix: 1",
                      speech)
        speech = _result(_call("fix_failing_test", {
            "action": "chain",
            "test": "test_calc.py::TestCalc::test_add",
            "repo_path": str(self.repo),
            "test_file": "test_calc.py",
            "suspect_files": ["calc.py"],
            "fixed_path": str(self.repo / "calc.py"),
            "fixed_content": CALC_FIXED}))
        self.assertIn("Fixed test_calc.py::TestCalc::test_add", speech)
        self.assertIn("verified it", speech)
        # The fix landed, and only in the suspect file.
        self.assertEqual((self.repo / "calc.py").read_text(
            encoding="utf-8"), CALC_FIXED)
        diff = subprocess.run(
            ["git", "-C", str(self.repo), "diff", "--name-only"],
            capture_output=True, text=True, check=True).stdout
        self.assertEqual(diff.split(), ["calc.py"])
        # A second verify still holds (idempotent).
        speech = _result(_call("fix_failing_test", {
            "action": "verify_fix",
            "test": "test_calc.py::TestCalc::test_add",
            "repo_path": str(self.repo),
            "test_file": "test_calc.py",
            "suspect_files": ["calc.py"],
            # Merge to main #3 (2026-12-06): before_failures must be
            # in the runner's id form (pytest form here) or
            # compare_failure_sets can never match the fixed test.
            "before_failures": ["test_calc.py::TestCalc::test_add"]}))
        self.assertIn("Verified", speech)

    def test_voice_reports_no_bug_when_the_test_passes(self):
        speech = _result(_call("fix_failing_test", {
            "action": "reproduce",
            "test": "test_calc.py::TestCalc::test_sub",
            "repo_path": str(self.repo),
            "test_file": "test_calc.py"}))
        self.assertIn("did not fail", speech)


# ---------------------------------------------------------------------------
# W-12 — a booking by voice shows the confirmation trail
# ---------------------------------------------------------------------------

class TestVoiceBookingTrail(unittest.TestCase):
    """W-12: the trail, with amounts agreeing, every time."""

    def test_voice_booking_trail_amounts_agree(self):
        trail = "flight-1"
        speech = _result(_call("booking_trail", {
            "action": "start", "trail_id": trail,
            "request": {"what": "flight to Mumbai",
                        "when": "next Friday", "who": "me"}}))
        self.assertIn("Started the booking trail", speech)
        _result(_call("booking_trail", {
            "action": "record_option", "trail_id": trail,
            "option": {"price": 249.0, "payee": "Airline",
                       "terms": "refundable",
                       "url": "https://example.test/flight",
                       "at": "2026-12-06T10:00"}}))
        _result(_call("booking_trail", {
            "action": "record_confirm", "trail_id": trail,
            "confirm": {"request_id": "r1", "amount": 249.0,
                        "payee": "Airline",
                        "user_yes": "yes, book it",
                        "at": "2026-12-06T10:01"}}))
        speech = _result(_call("booking_trail", {
            "action": "record_amounts", "trail_id": trail,
            "pay_page_total": 249.0, "charged_amount": 249.0,
            "order_ref": "ABC123"}))
        self.assertIn("agree", speech)
        rendered = _result(_call("booking_trail", {
            "action": "show", "trail_id": trail}))
        self.assertIn("# Booking trail", rendered)
        self.assertIn("249.0", rendered)
        self.assertIn("ABC123", rendered)
        self.assertIn("Amounts agree.", rendered)
        self.assertIn("yes, book it", rendered)
        self.assertNotIn("card", rendered.lower().replace(
            "card details", ""))

    def test_voice_booking_trail_halts_on_mismatch(self):
        trail = "flight-2"
        _result(_call("booking_trail", {
            "action": "start", "trail_id": trail,
            "request": {"what": "hotel", "when": "tonight"}}))
        _result(_call("booking_trail", {
            "action": "record_confirm", "trail_id": trail,
            "confirm": {"request_id": "r2", "amount": 100.0,
                        "payee": "Hotel", "user_yes": "yes",
                        "at": "2026-12-06T10:02"}}))
        speech = _result(_call("booking_trail", {
            "action": "record_amounts", "trail_id": trail,
            "pay_page_total": 120.0, "charged_amount": 120.0,
            "order_ref": "XYZ"}))
        self.assertIn("HALT", speech)
        self.assertIn("do not agree", speech)


# ---------------------------------------------------------------------------
# W-35 — the four non-game chains, driven by voice end to end
# ---------------------------------------------------------------------------

#: The Fusion script the brain drafts: a real Python script that
#: writes a real binary STL for a 100 x 100 x 150 mm box.
STL_SCRIPT = '''
import struct
H = 150.0
V = [(0,0,0),(100,0,0),(100,100,0),(0,100,0),
     (0,0,H),(100,0,H),(100,100,H),(0,100,H)]
F = [(0,2,1),(0,3,2),(4,5,6),(4,6,7),
     (0,1,5),(0,5,4),(1,2,6),(1,6,5),
     (2,3,7),(2,7,6),(3,0,4),(3,4,7)]
with open("phone_stand.stl", "wb") as fh:
    fh.write(b"\\0" * 80)
    fh.write(struct.pack("<I", len(F)))
    for a, b, c in F:
        fh.write(struct.pack("<12fH", 0, 0, 0,
                             *V[a], *V[b], *V[c], 0))
print("wrote phone_stand.stl")
'''

#: The same script with the wrong height (15 mm, not 150 mm) —
#: the deliberate break for the fix loop.
STL_SCRIPT_WRONG = STL_SCRIPT.replace("H = 150.0", "H = 15.0")

#: The slicer command: a real command that reads the real STL and
#: writes real G-code — not PrusaSlicer, which is not installed
#: in this lab. (The chain sequences and verifies the command; it
#: does not invent the slicer.)
SLICE_COMMAND = (
    "python3 -c 'import struct; d=open(\"phone_stand.stl\",\"rb\").read(); "
    "n=struct.unpack(\"<I\", d[80:84])[0]; "
    "open(\"phone_stand.gcode\",\"w\").write(\"\".join("
    "\"G1 Z%.2f F7200 ; layer %d\\n\" % (0.2*(i+1), i+1) "
    "for i in range(750)))' "
    "> slice.log 2>&1; echo VYUK_EXIT:$? >> slice.log"
)


class TestVoiceProofChains(unittest.TestCase):
    """W-35: Fusion, video edit, DAW, migration by voice."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = Path(self._tmp.name)
        reset_tool_budget()

    def tearDown(self):
        reset_tool_budget()
        self._tmp.cleanup()

    # -- Fusion --
    def test_voice_fusion_chain(self):
        wd = self.work / "fusion"
        wd.mkdir()
        speech = _result(_call("run_proof_chain", {
            "chain": "fusion",
            "inputs": {
                "work_dir": str(wd),
                "script_name": "fusion_script.py",
                "script": STL_SCRIPT,
                "stl_name": "phone_stand.stl",
                "spec_height_mm": 150,
                "fusion_command": "python3 fusion_script.py "
                                  "> fusion.log 2>&1; "
                                  "echo VYUK_EXIT:$? >> fusion.log",
                "fixed_script": STL_SCRIPT,
                "slice_command": SLICE_COMMAND,
                "gcode_name": "phone_stand.gcode",
            }}))
        self.assertIn("ran end to end", speech)
        self.assertIn("7 steps", speech)
        from core.brain.teach import stl_bounds
        measured = stl_bounds((wd / "phone_stand.stl").read_bytes())
        self.assertEqual(measured["size_mm"]["z"], 150.0)
        self.assertEqual(measured["triangles"], 12)
        layers = [line for line in (wd / "phone_stand.gcode")
                  .read_text(encoding="utf-8").splitlines()
                  if line.startswith("G1 Z")]
        self.assertEqual(len(layers), 750)

    def test_voice_fusion_chain_fixes_wrong_height(self):
        wd = self.work / "fusion-fix"
        wd.mkdir()
        speech = _result(_call("run_proof_chain", {
            "chain": "fusion",
            "inputs": {
                "work_dir": str(wd),
                "script_name": "fusion_script.py",
                "script": STL_SCRIPT_WRONG,
                "stl_name": "phone_stand.stl",
                "spec_height_mm": 150,
                "fusion_command": "python3 fusion_script.py "
                                  "> fusion.log 2>&1; "
                                  "echo VYUK_EXIT:$? >> fusion.log",
                "fixed_script": STL_SCRIPT,
                "slice_command": SLICE_COMMAND,
                "gcode_name": "phone_stand.gcode",
            }}))
        self.assertIn("ran end to end", speech)
        from core.brain.teach import stl_bounds
        measured = stl_bounds((wd / "phone_stand.stl").read_bytes())
        self.assertEqual(measured["size_mm"]["z"], 150.0)

    # -- Video edit (transcribe step wired by W-80) --
    def test_voice_video_chain(self):
        wd = self.work / "video"
        wd.mkdir()
        clip1 = wd / "clip1.mp4"
        clip2 = wd / "clip2.mp4"
        clip1.write_bytes(b"")
        clip2.write_bytes(b"")
        # The keep_ranges come from test-supplied segments standing
        # in for the transcript W-80 will produce: 15 s + 15 s.
        keep = json.dumps([
            {"source": str(clip1), "start": 10.0, "end": 25.0},
            {"source": str(clip2), "start": 5.0, "end": 20.0}])
        # The Resolve import/export commands are real shell commands
        # that verify the real OTIO / write the real export — not
        # Resolve itself, which is not installed in this lab.
        speech = _result(_call("run_proof_chain", {
            "chain": "video_edit",
            "inputs": {
                "work_dir": str(wd),
                "clip_paths": [str(clip1), str(clip2)],
                "timeline_name": "cut30",
                "keep_ranges": keep,
                "job_dir": str(wd / "job"),
                "target_seconds": 30.0,
                "resolve_import_command":
                    "python3 -c 'import json,pathlib; "
                    "d=json.loads(pathlib.Path(\"job/cut30.otio\")"
                    ".read_text()); "
                    "assert len(d[\"tracks\"][0][\"children\"])==2' "
                    "> resolve_import.log 2>&1; "
                    "echo VYUK_EXIT:$? >> resolve_import.log",
                "resolve_export_command":
                    "python3 -c 'open(\"export.mp4\",\"wb\")"
                    ".write(b\"FAKE-VIDEO\"); "
                    "open(\"export_duration.txt\",\"w\").write(\"30.0\")' "
                    "> resolve_export.log 2>&1; "
                    "echo VYUK_EXIT:$? >> resolve_export.log",
                "export_path": str(wd / "export.mp4"),
                "export_duration_path": str(wd / "export_duration.txt"),
            }}))
        self.assertIn("ran end to end", speech)
        self.assertIn("8 steps", speech)
        otio = json.loads((wd / "job" / "cut30.otio").read_text(
            encoding="utf-8"))
        children = otio["tracks"][0]["children"]
        self.assertEqual(len(children), 2)
        total = sum(c["source_range"]["duration_time"]["value"] / 30
                    for c in children)
        self.assertAlmostEqual(total, 30.0)
        self.assertTrue((wd / "export.mp4").exists())
        self.assertEqual((wd / "export_duration.txt").read_text(
            encoding="utf-8").strip(), "30.0")

    # -- DAW --
    def test_voice_daw_chain(self):
        wd = self.work / "daw"
        wd.mkdir()
        plan = {"bpm": 92, "notes": [
            {"pitch": 60, "start": 0, "duration": 1,
             "layer": "melody", "velocity": 90},
            {"pitch": 64, "start": 1, "duration": 1,
             "layer": "melody", "velocity": 90},
            {"pitch": 36, "start": 0, "duration": 2,
             "layer": "bass", "velocity": 100},
            {"pitch": 42, "start": 0, "duration": 1,
             "layer": "drums", "velocity": 80}]}
        # The LMMS project XML is the brain's composition, supplied
        # as an input; the LMMS open command is a real command
        # verifying the files exist — not LMMS itself.
        project_xml = (
            "<lmms-project><song><trackcontainer>"
            "<track name=\"melody\"/>"
            "<track name=\"bass\"/>"
            "</trackcontainer></song></lmms-project>")
        speech = _result(_call("run_proof_chain", {
            "chain": "daw",
            "inputs": {
                "work_dir": str(wd),
                "plan": plan,
                "project_xml": project_xml,
                "style": "lofi",
                "bpm": 92,
                "seconds": 8,
                "output_wav": str(wd / "beat.wav"),
                "lmms_command":
                    "python3 -c 'import pathlib; "
                    "assert pathlib.Path(\"beat.mmp\").exists(); "
                    "assert pathlib.Path(\"beat.wav\").exists()' "
                    "> lmms.log 2>&1; "
                    "echo VYUK_EXIT:$? >> lmms.log",
            }}))
        self.assertIn("ran end to end", speech)
        self.assertTrue((wd / "note_plan.json").exists())
        self.assertEqual(json.loads((wd / "note_plan.json").read_text(
            encoding="utf-8"))["notes"], plan["notes"])
        self.assertTrue((wd / "beat.mmp").exists())
        wav_path = wd / "beat.wav"
        self.assertTrue(wav_path.exists())
        with wave.open(str(wav_path), "rb") as wav:
            duration = wav.getnframes() / wav.getframerate()
        # generate_beat snaps to whole bars: 7.8 s for an 8 s ask
        # at 92 BPM is the tool's documented behaviour.
        self.assertGreaterEqual(duration, 8 - 240 / 92 - 0.05)
        self.assertLessEqual(duration, 8 + 10.0)

    # -- Migration --
    def test_voice_migration_chain(self):
        old = self.work / "old_pc"
        new = self.work / "new_pc"
        for base in (old, new):
            base.mkdir()
        files = {"Documents/notes.txt": b"meeting notes\n",
                 "Documents/todo.txt": b"buy milk\n",
                 "Pictures/photo.jpg": b"\x89PNG fake bytes"}
        for rel, data in files.items():
            path = old / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        speech = _result(_call("run_proof_chain", {
            "chain": "migration",
            "inputs": {
                "old_root": str(old),
                "new_root": str(new),
                "folders": ["Documents", "Pictures"],
                "run_id": "mig-1",
            }}))
        self.assertIn("ran end to end", speech)
        for rel, data in files.items():
            copied = new / rel
            self.assertTrue(copied.exists(), rel)
            self.assertEqual(copied.read_bytes(), data)
        ledger = json.loads((new / "migrations" / "mig-1.json")
                            .read_text(encoding="utf-8"))
        self.assertEqual(ledger["files"], 3)
        self.assertTrue(ledger["verified"])
        self.assertEqual(ledger["folders"],
                         ["Documents", "Pictures"])
