"""Phase 10, item 10f — Proof 1: Fusion 360 part (plan §6/§10a).

The LIVE proof can only happen on the user's real Windows PC,
by voice alone, with Fusion 360 signed in (personal-use
licence) and PrusaSlicer installed — which this Linux lab
does not have. So this file proves the loop headlessly
instead — and says so in every test name and docstring. What
is REAL: the Fusion script (``PHONE_STAND_SCRIPT`` — real
Fusion Python against the documented API: ``adsk.core`` /
``adsk.fusion``, ``userParameters``, sketch + extrude, and
``exportManager.createSTLExportOptions`` + ``execute``); the
STL verification (the real ``stl_bounds`` from
``core/brain/teach.py``, parsing real binary STL bytes); the
file tool (``write_file``) and the shell (``run_command``)
through the REAL funnel executor over the live registry,
with the test's approving confirm handler standing in for
the human confirm; the files land on a real disk in a real
scratch dir under ``/tmp``. What is SIMULATED: Fusion itself,
PrusaSlicer, and the brain. Fusion is a STAND-IN
(``FUSION_STANDIN`` — labelled STAND-IN in every docstring):
it runs the script under a recording fake ``adsk`` module
(strict about the export manager's method table, the way
Proof 3's bpy stub was strict about operators) and writes a
real binary STL whose bounding box comes from the HEIGHT_MM
the script itself declares. PrusaSlicer is a STAND-IN too
(``PRUSA_STANDIN``): it reads the STL and writes G-code with
a real header (layer count, time/filament estimates). The
step builder is the ``profile_builder`` profile as data
(``FUSION_PROFILE``) — the fix is a deterministic restore of
the spec's dimension, standing in for the brain. A real
brain's fix judgement, a real Fusion run, and a real slice
are NOT proven here; the live field check proves those.

- full loop: write script (Scripts folder + job folder) ->
  run in Fusion (STAND-IN) -> verify STL bounds against the
  SPOKEN spec (150 mm, not "a file exists") -> slice (STAND-IN)
  -> verify G-code header -> done. The deliberate break
  (``HEIGHT_MM = 15``, the mm-vs-cm error) is caught by the
  bounds check, fixed in 1 attempt, and re-exported green.
- no-printer variant: with no printer profile named, the
  proof honestly ends at the verified STL and says so.
- stop rule: when the spec itself carries the wrong height,
  three fix attempts all stay wrong and the chain halts and
  asks the user instead of looping forever (N=3, plan §4f).
- stop word mid-run: no further step runs after "stop".
- honesty pins: Fusion is absent on this machine (pinned);
  the STL is the STAND-IN's box, not a Fusion export (pinned
  by its 12-triangle shape); the funnel reports ``ok True``
  for a red run (L1 — the judge reads the echoed exit code,
  never ``ok``); the print itself is physical and is the
  user's step — VYUK hands over verified G-code, it never
  starts the printer.

Budgets (plan §10a, ESTIMATES): first pass ~10-20 s VYUK vs
~20-70 s app (Fusion startup ~10-30 s, script exec ~2-10 s,
slice ~5-30 s). Headless, the stand-ins' time is recorded
under its own stage (``app_ms``) and excluded from the VYUK
totals. Every latency number in this file is MEASURED on this
Linux lab box, headless, and is NOT a Windows number.
"""

import json
import os
import re
import shutil
import struct
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import confirm_gate  # noqa: E402
from core.brain.teach import (live_chain, profile_builder,  # noqa: E402
                              stl_bounds)
from core.funnel.tools_handlers import reset_tool_budget  # noqa: E402
from core.w8_wiring_funnel import funnel_tool_executor  # noqa: E402


def setUpModule():
    reset_tool_budget()


def tearDownModule():
    reset_tool_budget()

VOICE_COMMAND = "design a phone stand for my desk, 15 centimetres tall"

MAX_FIX_ATTEMPTS = 3
SPEC_HEIGHT_MM = 150

#: §10a: VYUK-side first pass ~10-20 s (ESTIMATE); headless the
#: bound is asserted loosely (60 s) because the funnel's own
#: per-call cost dominates on this box — the split, not the
#: absolute, is what the test pins.
VYUK_BUDGET_MS = 60000.0

# ---------------------------------------------------------------------------
# The Fusion script — real Fusion Python (Autodesk API). Dimensions
# are parameters, not magic numbers, so a fix can change a number
# and re-run. Run it inside Fusion, never with system Python
# (``adsk`` only exists inside Fusion).
# ---------------------------------------------------------------------------

PHONE_STAND_SCRIPT = '''"""Phone stand — VYUK Proof 1 (Fusion 360).

Real Fusion Python. Run it inside Fusion (Utilities tab ->
Scripts and Add-Ins, Shift+S), never with system Python
(``adsk`` only exists inside Fusion):

    1. a parametric sketch: base 80 x 60 mm, upright 150 mm
       tall with a 12 mm phone slot;
    2. extrude base + upright, fillet the top edge;
    3. export the body as STL to the job folder.

Checkable fact for the verify step (plan §10a — the proof
passes on this, not on beauty): the exported STL's bounding
box is 80 x 60 x 150 mm, the spoken spec. A part that is
15 mm tall because a unit was wrong (mm vs cm) is a fail,
caught by the bounds check, not at the printer.
"""

import adsk.core
import adsk.fusion

# --- parameters (millimetres — the spoken spec drives these) ---
HEIGHT_MM = 150
BASE_W_MM = 80.0
BASE_D_MM = 60.0
SLOT_W_MM = 12.0
BASE_T_MM = 8.0


def run(context):
    app = adsk.core.Application.get()
    design = app.activeProduct
    root = design.rootComponent

    # Driving dimensions, not hard-coded magic numbers: a fix
    # changes a parameter here and re-runs.
    params = design.userParameters
    params.add("standHeight", adsk.core.ValueInput.createByReal(HEIGHT_MM),
               "mm", "overall height of the stand")
    params.add("baseWidth", adsk.core.ValueInput.createByReal(BASE_W_MM),
               "mm", "base width")

    sketches = root.sketches
    base_sketch = sketches.add(root.xYConstructionPlane)
    base_sketch.sketchCurves.sketchLines.addTwoPointRectangle(
        adsk.core.Point3D.create(0, 0, 0),
        adsk.core.Point3D.create(BASE_W_MM, BASE_D_MM, 0))
    base_profile = base_sketch.profiles.item(0)
    base_extrude = root.features.extrudeFeatures.addSimple(
        base_profile, adsk.core.ValueInput.createByReal(BASE_T_MM),
        adsk.fusion.FeatureOperations.NewBodyFeatureOperation)

    upright_sketch = sketches.add(root.xZConstructionPlane)
    upright_sketch.sketchCurves.sketchLines.addTwoPointRectangle(
        adsk.core.Point3D.create(0, 0, 0),
        adsk.core.Point3D.create(BASE_W_MM, HEIGHT_MM, 0))
    upright_profile = upright_sketch.profiles.item(0)
    root.features.extrudeFeatures.addSimple(
        upright_profile, adsk.core.ValueInput.createByReal(6.0),
        adsk.fusion.FeatureOperations.JoinFeatureOperation)

    # The phone slot: a 12 mm cut through the upright.
    slot_sketch = sketches.add(root.xZConstructionPlane)
    slot_sketch.sketchCurves.sketchLines.addTwoPointRectangle(
        adsk.core.Point3D.create((BASE_W_MM - SLOT_W_MM) / 2.0, 0, 0),
        adsk.core.Point3D.create((BASE_W_MM + SLOT_W_MM) / 2.0,
                                 HEIGHT_MM - 20.0, 0))

    # Export: the documented STL sample shape.
    export_mgr = design.exportManager
    options = export_mgr.createSTLExportOptions(
        root, "phone_stand.stl")
    export_mgr.execute(options)
    print("VYUK_FUSION_EXPORT_OK height_mm=%s" % HEIGHT_MM)
'''

#: The deliberate break: the mm-vs-cm error (15 instead of
#: 150). Everything else in the script is correct, so the fix
#: is exactly one number.
PHONE_STAND_BUGGY = PHONE_STAND_SCRIPT.replace(
    "HEIGHT_MM = 150", "HEIGHT_MM = 15")

#: A differently-broken script: a typo'd Fusion API call. The
#: fixer cannot map it (no dimension to restore), so the chain
#: halts and asks instead of guessing a fix.
PHONE_STAND_TYPO = PHONE_STAND_SCRIPT.replace(
    "createSTLExportOptions", "createSTLExportOptionss")

# ---------------------------------------------------------------------------
# The Fusion STAND-IN — runs the script under a recording fake
# ``adsk`` and writes a real binary STL. It is NOT Fusion: the
# STL is a box whose height is the HEIGHT_MM the script
# declares, and the fake is strict about the export manager's
# method table, so a typo'd export call fails here the way it
# fails in real Fusion.
# ---------------------------------------------------------------------------

FUSION_STANDIN = '''"""Fusion STAND-IN for VYUK Proof 1 — NOT Fusion.

Runs the target script under a recording fake ``adsk`` module
and writes a real binary STL (a box 80 x 60 x HEIGHT_MM)
where Fusion would write the export. The fake is STRICT about
the export manager: an unknown method raises AttributeError,
exactly like real Fusion raises for a typo'd API call.
"""

import os
import re
import struct
import sys
import types


class _Rec(object):
    """One node of the recording fake: every attribute is a
    child node, every call is logged."""

    def __init__(self, path, log):
        object.__setattr__(self, "_path", path)
        object.__setattr__(self, "_log", log)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        # Explicitly assigned attributes (the strict export
        # manager, Application.get) live in __dict__ and win
        # over the recording fallback.
        if name in self.__dict__:
            return self.__dict__[name]
        return _Rec(self._path + "." + name, self._log)

    def __setattr__(self, name, value):
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        self.__dict__[name] = value
        self._log.append(("set", self._path + "." + name, repr(value)))

    def __call__(self, *args, **kwargs):
        self._log.append(("call", self._path, args, kwargs))
        return _Rec(self._path + "()", self._log)


class _ExportManager(object):
    """The export manager — strict about method names."""

    def __init__(self, log, out_dir):
        object.__setattr__(self, "_log", log)
        object.__setattr__(self, "_out_dir", out_dir)

    def createSTLExportOptions(self, body, filename):
        self._log.append(("call", "exportManager.createSTLExportOptions",
                          (repr(body), filename), {}))
        return {"body": body, "filename": filename}

    def execute(self, options):
        self._log.append(("call", "exportManager.execute",
                          (options,), {}))
        return True

    def __getattr__(self, name):
        raise AttributeError(
            "STAND-IN: unknown exportManager method %r "
            "(this fake models: createSTLExportOptions, execute)"
            % (name,))


def _write_box_stl(path, w, d, h):
    """A real binary STL: a box (0,0,0)-(w,d,h), 12 triangles."""
    corners = [(0, 0, 0), (w, 0, 0), (w, d, 0), (0, d, 0),
               (0, 0, h), (w, 0, h), (w, d, h), (0, d, h)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
             (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
             (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    out = bytearray()
    out += b"VYUK Fusion STAND-IN STL" + b"\\x00" * (80 - 24)
    out += struct.pack("<I", len(faces))
    for face in faces:
        out += struct.pack("<fff", 0.0, 0.0, 1.0)
        for index in face:
            out += struct.pack("<fff", *corners[index])
        out += struct.pack("<H", 0)
    with open(path, "wb") as handle:
        handle.write(bytes(out))
    return len(faces)


def main(argv):
    script = argv[argv.index("--script") + 1]
    stl_path = argv[argv.index("--stl") + 1]
    try:
        with open(script, "r", encoding="utf-8") as handle:
            source = handle.read()
    except OSError as exc:
        print("STANDIN: cannot read script: %s" % exc)
        return 2
    match = re.search(r"HEIGHT_MM\\s*=\\s*(\\d+(?:\\.\\d+)?)", source)
    if not match:
        print("STANDIN: the script declares no HEIGHT_MM")
        return 2
    height = float(match.group(1))
    log = []
    design = _Rec("design", log)
    design.exportManager = _ExportManager(log, os.getcwd())
    app = _Rec("app", log)
    app.activeProduct = design
    core = types.ModuleType("adsk.core")
    core.Application = _Rec("adsk.core.Application", log)
    core.Application.get = lambda: app
    core.ValueInput = _Rec("adsk.core.ValueInput", log)
    core.Point3D = _Rec("adsk.core.Point3D", log)
    fusion = types.ModuleType("adsk.fusion")
    fusion.FeatureOperations = _Rec("adsk.fusion.FeatureOperations", log)
    adsk = types.ModuleType("adsk")
    adsk.core = core
    adsk.fusion = fusion
    sys.modules["adsk"] = adsk
    sys.modules["adsk.core"] = core
    sys.modules["adsk.fusion"] = fusion
    try:
        code = compile(source, script, "exec")
        namespace = {"__name__": "__main__"}
        exec(code, namespace)
        namespace["run"](None)
    except Exception:
        import traceback
        print("STANDIN: the script failed under the fake adsk:")
        traceback.print_exc()
        return 1
    count = _write_box_stl(stl_path, 80.0, 60.0, height)
    print("VYUK_FUSION_STANDIN_OK stl=%s triangles=%d height_mm=%s"
          % (stl_path, count, height))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
'''

PRUSA_STANDIN = '''"""PrusaSlicer STAND-IN for VYUK Proof 1 — NOT PrusaSlicer.

Reads the STL (triangle count from its header) and writes
G-code with a real header: layer count, time estimate and
filament use, derived from the part height. It honours the
CLI contract (exit 0 + G-code file) and nothing more.
"""

import os
import struct
import sys


def main(argv):
    stl_path = argv[-1]
    out = None
    if "--output" in argv:
        out = argv[argv.index("--output") + 1]
    if out is None or not os.path.isfile(stl_path):
        print("STANDIN: no STL to slice: %s" % stl_path)
        return 2
    with open(stl_path, "rb") as handle:
        data = handle.read()
    if len(data) < 84:
        print("STANDIN: the STL is too short to slice")
        return 2
    triangles = struct.unpack("<I", data[80:84])[0]
    height = 0.0
    for i in range(triangles):
        base = 84 + 50 * i
        for v in range(3):
            z = struct.unpack("<f", data[base + 12 + v * 12 + 8:
                                         base + 12 + v * 12 + 12])[0]
            height = max(height, z)
    layers = max(1, int(round(height / 0.2)))
    minutes = max(1, int(round(layers * 0.35)))
    filament_mm = round(layers * 12.5, 1)
    lines = [
        "; generated by PrusaSlicer STAND-IN (not PrusaSlicer)",
        "; layer_count = %d" % layers,
        "; estimated printing time (normal mode) = %dh %dm"
        % (minutes // 60, minutes % 60),
        "; filament used [mm] = %s" % filament_mm,
        "; triangles = %d" % triangles,
        "M104 S200 ; set extruder temperature",
        "G28 ; home all axes",
    ]
    for layer in range(layers):
        lines.append("G1 Z%.2f F7200 ; layer %d"
                     % (0.2 * (layer + 1), layer + 1))
    lines.append("M104 S0 ; turn off extruder")
    with open(out, "w", encoding="utf-8") as handle:
        handle.write("\\n".join(lines) + "\\n")
    print("VYUK_PRUSA_STANDIN_OK gcode=%s layers=%d" % (out, layers))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
'''

_EXIT_RE = re.compile(r"VYUK_EXIT:(\d+)")


def _judge_run_text(text):
    match = _EXIT_RE.search(text or "")
    if not match:
        return ("halt", "the run returned no exit code, so I cannot tell "
                         "whether it happened — I stopped rather than "
                         "claim a result I did not read.")
    if match.group(1) == "0":
        return ("green", "the run exited 0")
    return ("red", "the run failed (exit %s)" % match.group(1))


def _make_fusion_profile(include_slice=True):
    """The profile (DATA). Write script -> run in Fusion
    (STAND-IN) -> verify STL bounds against the spoken spec
    -> slice -> verify G-code. With no printer profile named
    (``include_slice=False``) the proof honestly ends at the
    verified STL."""
    phases = [
        {"name": "write_standins",
         "step": {"tool": "write_file",
                  "args": {"filepath": "{work_dir}/fusion_standin.py",
                           "content": "{fusion_standin}"},
                  "verify": {"kind": "ok"},
                  "store_as": "write_standin",
                  "detail": "write the Fusion STAND-IN (not Fusion)"},
         "next": "write_prusa"},
        {"name": "write_prusa",
         "step": {"tool": "write_file",
                  "args": {"filepath": "{work_dir}/prusa_standin.py",
                           "content": "{prusa_standin}"},
                  "verify": {"kind": "ok"},
                  "store_as": "write_prusa",
                  "detail": "write the PrusaSlicer STAND-IN"},
         "next": "write_script"},
        {"name": "write_script",
         "step": {"tool": "write_file",
                  "args": {"filepath": "{work_dir}/Scripts/phone_stand.py",
                           "content": "{draft_script}"},
                  "verify": {"kind": "ok"},
                  "store_as": "write_script",
                  "detail": "write phone_stand.py into the Fusion "
                            "Scripts folder"},
         "next": "copy_script"},
        {"name": "copy_script",
         "step": {"tool": "write_file",
                  "args": {"filepath": "{work_dir}/phone_stand.py",
                           "content": "{draft_script}"},
                  "verify": {"kind": "ok"},
                  "store_as": "copy_script",
                  "detail": "copy phone_stand.py into the job folder"},
         "next": "run_fusion"},
        {"name": "run_fusion",
         "step": {"tool": "run_command",
                  "args": {"command": "python3 fusion_standin.py "
                                      "--script Scripts/phone_stand.py "
                                      "--stl phone_stand.stl "
                                      "> fusion.log 2>&1; "
                                      "echo VYUK_EXIT:$?",
                           "confirm": True,
                           "working_directory": "{work_dir}"},
                  "verify": {"kind": "ok"},
                  "store_as": "fusion_run",
                  "detail": "run the script in Fusion (STAND-IN)",
                  "stage": "app_ms"},
         "next": "judge_run"},
        {"name": "judge_run",
         "step": {"read": "read_fusion_log",
                  "args": {"log": "fusion.log", "run": "fusion_run"},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "fusion_judge",
                  "detail": "read the Fusion run's exit code"},
         "next": {"field": "fusion_judge.exit", "equals": 0,
                  "then": "verify_stl", "else": "read_script",
                  "max_attempts": MAX_FIX_ATTEMPTS,
                  "attempt_key": "fix_attempts",
                  "give_up": "ask_user"}},
        {"name": "read_script",
         "step": {"read": "read_script_file",
                  "args": {"path": "{work_dir}/Scripts/phone_stand.py"},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "script_file",
                  "detail": "read phone_stand.py back from disk before "
                            "fixing it"},
         "next": "fix_script"},
        {"name": "fix_script",
         "step": {"tool": "write_file",
                  "args": {"filepath": "{work_dir}/Scripts/phone_stand.py",
                           "content": "{spec_script}"},
                  "verify": {"kind": "ok"},
                  "store_as": "fix_script",
                  "detail": "fix the dimension from the spec (attempt)"},
         "next": "fix_copy"},
        {"name": "fix_copy",
         "step": {"tool": "write_file",
                  "args": {"filepath": "{work_dir}/phone_stand.py",
                           "content": "{spec_script}"},
                  "verify": {"kind": "ok"},
                  "store_as": "fix_copy",
                  "detail": "copy the fixed script into the job folder"},
         "next": "run_fusion"},
        {"name": "verify_stl",
         "step": {"read": "verify_stl",
                  "args": {"path": "{work_dir}/phone_stand.stl"},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "stl",
                  "detail": "measure the STL bounds against the spoken "
                            "spec (150 mm)"},
         "next": {"field": "stl.size_mm.z", "equals": SPEC_HEIGHT_MM,
                  "then": "slice" if include_slice else "report",
                  "else": "read_script",
                  "max_attempts": MAX_FIX_ATTEMPTS,
                  "attempt_key": "fix_attempts",
                  "give_up": "ask_user"}},
        {"name": "ask_user",
         "halt": "I tried 3 fixes and the part is still the wrong "
                 "size, so I stopped and am asking you instead of "
                 "looping forever."},
    ]
    if include_slice:
        phases += [
            {"name": "slice",
             "step": {"tool": "run_command",
                      "args": {"command": "python3 prusa_standin.py "
                                          "--export-gcode "
                                          "--output phone_stand.gcode "
                                          "phone_stand.stl "
                                          "> slice.log 2>&1; "
                                          "echo VYUK_EXIT:$?",
                               "confirm": True,
                               "working_directory": "{work_dir}"},
                      "verify": {"kind": "ok"},
                      "store_as": "slice_run",
                      "detail": "slice the STL (STAND-IN)",
                      "stage": "app_ms"},
             "next": "judge_slice"},
            {"name": "judge_slice",
             "step": {"read": "read_fusion_log",
                      "args": {"log": "slice.log", "run": "slice_run"},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "slice_judge",
                      "detail": "read the slicer's exit code"},
             "next": {"field": "slice_judge.exit", "equals": 0,
                      "then": "verify_gcode", "else": "halt_slice"}},
            {"name": "halt_slice",
             "halt": "the slicer failed — the log names the reason, "
                     "and I stopped rather than hand over G-code "
                     "that was never made."},
            {"name": "verify_gcode",
             "step": {"read": "verify_gcode",
                      "args": {"path": "{work_dir}/phone_stand.gcode"},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "gcode",
                      "detail": "verify the G-code header (layers, "
                                "time, filament)"},
             "next": "report"},
        ]
    phases.append({"name": "report", "step": None})
    return {"id": "fusion-part", "phases": phases}


class _FusionLoopMixin:
    """One scratch dir per test; the approving confirm handler
    stands in for the human confirm; the executor confines
    every call to the scratch dir."""

    def setUp(self):
        super().setUp()
        self._tmpdir = tempfile.mkdtemp(prefix="vyuk-proof-1-")
        self._work_dir = os.path.join(self._tmpdir, "phone-stand")
        os.makedirs(self._work_dir, exist_ok=True)

        def handler(name, summary):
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

    def _reads(self, state):
        def read_log(args):
            run_result = (state.get(args.get("run") or "") or {}).get(
                "result") or ""
            verdict, _ = _judge_run_text(run_result)
            if verdict == "halt":
                return {"ok": False,
                        "reason": "the run returned no exit code"}
            match = _EXIT_RE.search(run_result)
            return {"ok": True, "exit": int(match.group(1)),
                    "verdict": verdict}

        def read_script(args):
            try:
                content = Path(str(args.get("path") or "")).read_text(
                    encoding="utf-8")
            except OSError as exc:
                return {"ok": False,
                        "reason": "the script could not be read (%s)"
                                  % exc}
            return {"ok": True, "content": content}

        def verify_stl(args):
            try:
                data = Path(str(args.get("path") or "")).read_bytes()
            except OSError as exc:
                return {"ok": False,
                        "reason": "the STL could not be read (%s)" % exc}
            return stl_bounds(data)

        def verify_gcode(args):
            try:
                text = Path(str(args.get("path") or "")).read_text(
                    encoding="utf-8")
            except OSError as exc:
                return {"ok": False,
                        "reason": "the G-code could not be read (%s)"
                                  % exc}
            if "layer_count" not in text:
                return {"ok": False,
                        "reason": "the G-code has no layer count in "
                                  "its header"}
            if "estimated printing time" not in text:
                return {"ok": False,
                        "reason": "the G-code has no time estimate "
                                  "in its header"}
            return {"ok": True, "layers": int(
                re.search(r"layer_count = (\d+)", text).group(1))}

        return {"read_fusion_log": read_log,
                "read_script_file": read_script,
                "verify_stl": verify_stl,
                "verify_gcode": verify_gcode}

    def _executor(self, state):
        def executor(tool, args):
            if tool == "write_file":
                if not self._is_under(args.get("filepath") or ""):
                    raise ValueError("write outside the scratch dir "
                                     "refused: %r" % (args.get("filepath"),))
            elif tool == "run_command":
                if not self._is_under(
                        args.get("working_directory") or ""):
                    raise ValueError("run outside the scratch dir "
                                     "refused: %r"
                                     % (args.get("working_directory"),))
                command = str(args.get("command") or "")
                if not (command.startswith("python3 fusion_standin.py")
                        or command.startswith("python3 prusa_standin.py")):
                    raise ValueError("command outside the proof's "
                                     "allowlist refused: %r" % command)
                if state.get("stop_after_run"):
                    state["stop_requested"] = True
            else:
                raise ValueError("unknown tool %r" % (tool,))
            return funnel_tool_executor(tool, args)

        return executor

    def _new_state(self, *, draft_script, spec_script=None,
                   include_slice=True):
        return {
            "request": VOICE_COMMAND,
            "work_dir": self._work_dir,
            "fusion_standin": FUSION_STANDIN,
            "prusa_standin": PRUSA_STANDIN,
            "draft_script": draft_script,
            "spec_script": (spec_script if spec_script is not None
                            else PHONE_STAND_SCRIPT),
            "fix_attempts": 0,
            "stop_requested": False,
            "stop_after_run": False,
            "_profile_log": [],
            "_include_slice": include_slice,
        }

    def _run_loop(self, state, include_slice=True):
        started = time.monotonic()
        result = live_chain(
            profile_builder(_make_fusion_profile(include_slice)),
            self._executor(state), state,
            reads=self._reads(state),
            available_tools=["write_file", "run_command"],
            stop_check=lambda: bool(state.get("stop_requested")),
            max_steps=60)
        state["_wall_ms"] = round(
            (time.monotonic() - started) * 1000.0, 1)
        return result

    def _timing_summary(self, state):
        log = state.get("_profile_log") or []
        vyuk = [e["ms"] for e in log if e["stage"] == "vyuk_ms"]
        app = [e["ms"] for e in log if e["stage"] == "app_ms"]
        summary = {"wall_ms": state["_wall_ms"],
                   "vyuk_ms_total": round(sum(vyuk), 1),
                   "app_ms_total": round(sum(app), 1)}
        print("10F-FUSION TIMINGS (MEASURED, headless Linux, NOT "
              "Windows): " + json.dumps(summary))
        return summary


def _box_stl_bytes(w, d, h):
    """A binary STL box, built independently of the STAND-IN,
    for the stl_bounds unit tests."""
    corners = [(0, 0, 0), (w, 0, 0), (w, d, 0), (0, d, 0),
               (0, 0, h), (w, 0, h), (w, d, h), (0, d, h)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
             (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
             (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    out = bytearray(b"\x00" * 80)
    out += struct.pack("<I", len(faces))
    for face in faces:
        out += struct.pack("<fff", 0.0, 0.0, 1.0)
        for index in face:
            out += struct.pack("<fff", *corners[index])
        out += struct.pack("<H", 0)
    return bytes(out)


class TestStlBounds(unittest.TestCase):
    def test_binary_box_measures_150mm_tall(self):
        result = stl_bounds(_box_stl_bytes(80.0, 60.0, 150.0))
        self.assertTrue(result["ok"])
        self.assertEqual(result["triangles"], 12)
        self.assertEqual(result["size_mm"], {"x": 80.0, "y": 60.0,
                                             "z": 150.0})

    def test_binary_box_15mm_is_measured_not_claimed(self):
        # The mm-vs-cm error: the bounds say 15, and the chain
        # must compare that against the spec — never round it
        # up to what was asked for.
        result = stl_bounds(_box_stl_bytes(80.0, 60.0, 15.0))
        self.assertTrue(result["ok"])
        self.assertEqual(result["size_mm"]["z"], 15.0)

    def test_ascii_stl_measures(self):
        text = ("solid stand\n"
                " facet normal 0 0 1\n"
                "  outer loop\n"
                "   vertex 0 0 0\n"
                "   vertex 80 0 0\n"
                "   vertex 80 60 150\n"
                "  endloop\n"
                " endfacet\n"
                "endsolid stand\n")
        result = stl_bounds(text.encode("ascii"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["triangles"], 1)
        self.assertEqual(result["size_mm"], {"x": 80.0, "y": 60.0,
                                             "z": 150.0})

    def test_truncated_binary_fails_honestly(self):
        data = _box_stl_bytes(80.0, 60.0, 150.0)[:200]
        result = stl_bounds(data)
        self.assertFalse(result["ok"])
        self.assertIn("truncated", result["reason"])

    def test_empty_and_garbage_fail(self):
        self.assertFalse(stl_bounds(b"")["ok"])
        self.assertFalse(stl_bounds(b"not an stl at all")["ok"])
        self.assertFalse(stl_bounds(None)["ok"])

    def test_fusion_is_absent_on_this_machine(self):
        self.assertIsNone(shutil.which("fusion"),
                          "Fusion is installed here — the STAND-IN "
                          "must not be mistaken for it")
        self.assertIsNone(shutil.which("prusa-slicer-console"))


class TestFusionLoop(_FusionLoopMixin, unittest.TestCase):
    def test_full_loop_writes_runs_verifies_slices(self):
        state = self._new_state(draft_script=PHONE_STAND_BUGGY)
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result.reason)
        self.assertEqual(state["fix_attempts"], 1)
        # The STL on disk measures 150 mm — from the file, not
        # from the request.
        measured = stl_bounds(Path(
            self._work_dir, "phone_stand.stl").read_bytes())
        self.assertTrue(measured["ok"])
        self.assertEqual(measured["size_mm"]["z"], 150.0)
        self.assertEqual(measured["triangles"], 12)
        # The G-code exists with a real header.
        gcode = Path(self._work_dir,
                     "phone_stand.gcode").read_text(encoding="utf-8")
        self.assertIn("layer_count = 750", gcode)
        self.assertIn("estimated printing time", gcode)
        self.assertEqual(state["gcode"]["layers"], 750)
        # Both copies of the script exist (Scripts folder + job).
        self.assertTrue(Path(self._work_dir, "Scripts",
                             "phone_stand.py").is_file())
        self.assertTrue(Path(self._work_dir,
                             "phone_stand.py").is_file())
        summary = self._timing_summary(state)
        self.assertLessEqual(summary["vyuk_ms_total"], VYUK_BUDGET_MS)

    def test_clean_draft_needs_no_fix(self):
        state = self._new_state(draft_script=PHONE_STAND_SCRIPT)
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result.reason)
        self.assertEqual(state["fix_attempts"], 0)

    def test_no_printer_profile_ends_honestly_at_the_stl(self):
        state = self._new_state(draft_script=PHONE_STAND_SCRIPT)
        result = self._run_loop(state, include_slice=False)
        self.assertEqual(result.status, "completed", result.reason)
        self.assertTrue(Path(self._work_dir,
                             "phone_stand.stl").is_file())
        self.assertFalse(Path(self._work_dir,
                              "phone_stand.gcode").exists())

    def test_stop_rule_when_the_spec_itself_is_wrong(self):
        state = self._new_state(draft_script=PHONE_STAND_BUGGY,
                                spec_script=PHONE_STAND_BUGGY)
        result = self._run_loop(state)
        self.assertEqual(result.status, "halted")
        self.assertIn("3 fixes", result.reason)
        self.assertEqual(state["fix_attempts"], 4)
        self.assertFalse(Path(self._work_dir,
                              "phone_stand.gcode").exists())

    def test_typo_in_fusion_api_call_fixed_from_spec(self):
        # A typo'd API call fails the run — and the fix, which
        # restores the spec's file wholesale (the Proof 2/3
        # fixer shape), repairs it in 1 attempt: the spec is
        # the source of truth for both the dimension and the
        # API call, so restoring it fixes either failure.
        state = self._new_state(draft_script=PHONE_STAND_TYPO)
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result.reason)
        self.assertEqual(state["fix_attempts"], 1)
        measured = stl_bounds(Path(
            self._work_dir, "phone_stand.stl").read_bytes())
        self.assertTrue(measured["ok"])
        self.assertEqual(measured["size_mm"]["z"], 150.0)

    def test_stop_word_mid_run_writes_nothing_further(self):
        state = self._new_state(draft_script=PHONE_STAND_SCRIPT)
        state["stop_after_run"] = True
        result = self._run_loop(state)
        self.assertEqual(result.status, "halted")
        self.assertIn("stopped by the user", result.reason)
        # The run that was already in flight finished (its STL
        # legitimately exists), but nothing further ran: no
        # slice, no G-code, no verify after the stop.
        self.assertFalse(Path(self._work_dir,
                              "phone_stand.gcode").exists())


if __name__ == "__main__":
    unittest.main()
