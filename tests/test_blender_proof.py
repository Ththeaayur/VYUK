"""Phase 9 — Proof 3: Blender scene via script-and-verify
(plan §5b, §6).

The LIVE proof can only happen on the user's real Windows PC,
by voice alone, with Blender installed — which this Linux lab
does not have. ``which blender`` finds nothing here, and this
file proves the loop headlessly instead — and says so in every
test name and docstring. What is REAL: the Blender Python
script (``CABIN_SCRIPT`` — a real ``bpy`` script, written
against the documented Blender 4.x API, EEVEE id resolved by
``bpy.app.version``); the file tool (``write_file``) and the
shell (``run_command``) go through the REAL funnel executor
over the live registry, with the test's approving confirm
handler standing in for the human confirm; the files land on
a real disk in a real scratch dir under ``/tmp``; the
script's call shape is checked by executing it against a
RECORDING ``bpy`` STUB (``BPY_STUB_MODULE`` — labelled STUB
in every docstring, never a Blender run); the chain shape is
proved with a STAND-IN for Blender's CLI (``STANDIN_SCRIPT``
— labelled STAND-IN in every docstring — it honours
Blender's CLI contract: exit code + a render-output file,
and nothing more). What is SIMULATED: Blender itself, and
the brain. The stand-in runs the script under the stub and
writes a minimal PNG placeholder where Blender would write
the render — the file proves the chain wrote a file at the
render path, not that Blender rendered anything. The step
builder — which line to fix, from the failure just read — is
a deterministic spec-driven stand-in for the brain (it holds
the correct script in the chain state and restores the line
the failure names). A real brain's fix judgement, and a real
render judged by eye, are NOT proven here; the live field
check proves those. What is NOT the proof: the screen. On
Linux the failure is read from the Blender log file and the
render is checked as bytes (PNG magic + the script's own
completion marker), not from pixels — the Windows live run
must still prove the same loop when the render is a real
image on a real screen (§7).

- script validity: the scene script parses, compiles, and
  executes cleanly under the recording stub, making exactly
  the ``bpy`` calls the scene needs (terrain, cabin, roof,
  materials, sun, camera, render settings) — and the stub
  refuses an unknown operator, so a typo'd op fails here
  the way it fails in real Blender.
- chain shape: write script -> run it (STAND-IN) -> read the
  log -> judge by the echoed exit code -> on red, read the
  script back, fix the named line, re-run -> on green,
  verify the render file -> done. The deliberate break (a
  typo'd ``primitive_cube_add``) goes red, is read, fixed in
  1 attempt, and re-runs green.
- break-after-green: a green scene is broken afterwards by
  a bad edit, and a second loop repairs it green.
- stop rule: when the spec itself is wrong, three fix
  attempts all stay red and the chain halts and asks the user
  instead of looping forever (N=3, plan §4f).
- stop word mid-loop: no further step runs after "stop".
- honesty pins: Blender is absent on this machine (pinned);
  the render file is the stand-in's placeholder PNG, not a
  Blender render (pinned by its 128x72 size and the
  ``VYUK_STANDIN_RENDER_OK`` marker); the funnel reports
  ``ok True`` for a red run (L1 — the judge reads the echoed
  exit code, never ``ok``).

Budgets (plan §4e): <= 90 s per script -> render -> verify
iteration (p95, EXCLUDING Blender's own render time, which
is reported separately). Headless, the render step's time is
the STAND-IN's time — it is recorded under its own stage
(``render_ms``) and excluded from the iteration totals, so
the budget assertion covers VYUK's own steps only (write,
invoke, read, decide, fix), exactly as §4e defines it.
"""

import ast
import contextlib
import io
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import confirm_gate  # noqa: E402
from core.brain.teach import live_chain  # noqa: E402
from core.w8_wiring_funnel import funnel_tool_executor  # noqa: E402

#: The voice command, exactly as spoken. There is no Blender
#: registry tool and this proof builds none — the voice entry
#: in production is the brain's normal multi-turn tool use
#: (``write_file`` / ``run_command`` in sequence), with this
#: loop as its pattern. The headless proof drives the same
#: builder directly, the way Proof 2 drove its builder.
VOICE_COMMAND = "make me a low-poly cabin on a hill at sunset"

#: The stable path of the proof scene script — the file the
#: user runs in Blender on their PC. It is proof scaffolding,
#: not product code, so it lives under /tmp and is NOT
#: committed; the test file's ``CABIN_SCRIPT`` is its source
#: of truth (see ``write_proof_script``), and the test below
#: pins that the two agree whenever the file exists.
PROOF_SCRIPT_PATH = "/tmp/vyuk_proof3_cabin.py"

#: The Blender CLI shape the chain invokes (plan §4f). The
#: script builds the scene only; the CLI renders it. ``-o``
#: overrides the script's default output path, ``-f 1``
#: renders frame 1. The headless chain replaces ``blender``
#: with the STAND-IN (same flags, same contract).
BLENDER_CLI = ("blender --background --python cabin_sunset.py "
               "--render-output cabin_sunset.png --render-frame 1")

MAX_FIX_ATTEMPTS = 3

#: §4e: <= 90 s per script -> render -> verify iteration (p95),
#: excluding Blender's own render time.
ITERATION_BUDGET_MS = 90000.0

# ---------------------------------------------------------------------------
# The proof scene script — real Blender Python (bpy), Blender 4.x.
# Run it inside Blender, never with system Python (there is no
# bpy outside Blender). Deterministic: no randomness, no
# add-ons, no external files, no network.
# ---------------------------------------------------------------------------

CABIN_SCRIPT = '''"""Low-poly cabin on a hill at sunset — VYUK Proof 3 scene.

Real Blender Python. Run it inside Blender, not with system
Python (``bpy`` only exists inside Blender):

    blender --background --python cabin_sunset.py \\
        --render-output cabin_sunset.png --render-frame 1

or open Blender, switch to the Scripting workspace, open this
file, Run Script, then F12 to render. The script builds the
scene only — it never calls render itself; the CLI (or F12)
renders it, so the script stays re-runnable without
double-rendering.

Targets Blender 4.x (the EEVEE engine id is resolved from
``bpy.app.version``: ``BLENDER_EEVEE_NEXT`` on 4.2-4.5,
``BLENDER_EEVEE`` on 4.0/4.1 and 5.0+). No add-ons, no
external files, no network. Deterministic: the same script
always builds the same scene.

Checkable facts for the verify step (plan §5b — the proof
passes on these, not on beauty; VYUK places geometry, it
cannot art-direct): a cabin (walls + prism roof + door +
lit windows + chimney) stands on the crest of a hill, three
or more pines stand on the slope, a low warm sun lights the
front face, the sky is warm orange, and the camera frames
the cabin. The first renders will be ugly — that is the
taste limit, stated honestly, not a failure of the loop.
"""

import math

import bpy
from mathutils import Vector

# --- dimensions (metres, Blender units) ----------------------------------
CABIN_W, CABIN_D, CABIN_H = 4.0, 3.2, 2.4
ROOF_H = 1.4
TERRAIN_SIZE, TERRAIN_DIVISIONS = 30.0, 24


def hill_height(x, y):
    """One smooth gaussian hill, peak ~2.0 at the origin, so the
    cabin sits on the crest and the ground falls away on all
    sides."""
    return 2.0 * math.exp(-(x * x + y * y) / 18.0)


GROUND_Z = hill_height(0.0, 0.0)


def make_material(name, rgb, emission=None, emission_strength=0.0):
    """A Principled BSDF material by name. ``emission`` turns a
    material into a light source (the cabin windows)."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes["Principled BSDF"]
    bsdf.inputs["Base Color"].default_value = (*rgb, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.9
    if emission is not None:
        bsdf.inputs["Emission Color"].default_value = (*emission, 1.0)
        bsdf.inputs["Emission Strength"].default_value = emission_strength
    return mat


GRASS = make_material("Grass", (0.23, 0.42, 0.16))
WOOD = make_material("CabinWood", (0.45, 0.29, 0.14))
ROOF = make_material("Roof", (0.45, 0.12, 0.10))
DOOR = make_material("Door", (0.25, 0.14, 0.07))
WINDOW = make_material("WindowLit", (0.10, 0.08, 0.05),
                       emission=(1.0, 0.62, 0.18),
                       emission_strength=6.0)
STONE = make_material("ChimneyStone", (0.42, 0.42, 0.44))
PINE = make_material("Pine", (0.10, 0.28, 0.14))
TRUNK = make_material("Trunk", (0.30, 0.20, 0.10))


def build_terrain():
    """The hill: a subdivided grid mesh displaced by
    ``hill_height``, flat-shaded (low-poly by construction)."""
    verts = []
    faces = []
    step = TERRAIN_SIZE / TERRAIN_DIVISIONS
    for j in range(TERRAIN_DIVISIONS + 1):
        y = -TERRAIN_SIZE / 2.0 + j * step
        for i in range(TERRAIN_DIVISIONS + 1):
            x = -TERRAIN_SIZE / 2.0 + i * step
            verts.append((x, y, hill_height(x, y)))
    for j in range(TERRAIN_DIVISIONS):
        for i in range(TERRAIN_DIVISIONS):
            a = j * (TERRAIN_DIVISIONS + 1) + i
            b = a + 1
            c = a + TERRAIN_DIVISIONS + 1
            d = c + 1
            faces.append((a, c, d, b))
    mesh = bpy.data.meshes.new("HillMesh")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new("Hill", mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.data.materials.append(GRASS)
    return obj


def add_box(name, location, scale, material):
    """One box part: a cube primitive, scaled and named."""
    bpy.ops.mesh.primitive_cube_add(location=location, scale=scale)
    obj = bpy.context.active_object
    obj.name = name
    obj.data.materials.append(material)
    return obj


def build_roof():
    """The roof: a triangular prism built from raw vertices
    (a cube cannot be a prism). Winding is outward on every
    face, so the slopes shade correctly."""
    w, d, h, rh = CABIN_W + 0.6, CABIN_D + 0.6, CABIN_H, ROOF_H
    z0 = GROUND_Z + h
    verts = [(-w / 2, -d / 2, z0), (w / 2, -d / 2, z0),
             (0, -d / 2, z0 + rh),
             (-w / 2, d / 2, z0), (w / 2, d / 2, z0),
             (0, d / 2, z0 + rh)]
    faces = [(0, 1, 2), (3, 5, 4), (0, 3, 4, 1),
             (0, 2, 5, 3), (1, 4, 5, 2)]
    mesh = bpy.data.meshes.new("RoofMesh")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new("Roof", mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.data.materials.append(ROOF)
    return obj


def build_cabin():
    """Walls, roof, door, lit windows, chimney. The front face
    is -Y (the camera looks from -Y); windows sit slightly
    proud of the walls so they read as lit panes, not paint."""
    add_box("CabinWalls",
            (0, 0, GROUND_Z + CABIN_H / 2),
            (CABIN_W / 2, CABIN_D / 2, CABIN_H / 2), WOOD)
    build_roof()
    add_box("Door",
            (0, -CABIN_D / 2 - 0.03, GROUND_Z + 0.85),
            (0.45, 0.06, 0.85), DOOR)
    for side in (-1.2, 1.2):
        add_box("WindowFront",
                (side, -CABIN_D / 2 - 0.03, GROUND_Z + 1.5),
                (0.4, 0.06, 0.4), WINDOW)
    add_box("WindowSide",
            (CABIN_W / 2 + 0.03, 0, GROUND_Z + 1.5),
            (0.06, 0.4, 0.4), WINDOW)
    roof_z_at_chimney = (GROUND_Z + CABIN_H
                         + ROOF_H * (1.0 - 1.2 / ((CABIN_W + 0.6) / 2.0)))
    add_box("Chimney",
            (1.2, 0.6, roof_z_at_chimney + 0.45),
            (0.3, 0.3, 0.6), STONE)


def add_pine(x, y, scale=1.0):
    """One low-poly pine: a trunk cylinder and three stacked
    8-sided cones, standing on the hill surface."""
    base_z = hill_height(x, y)
    bpy.ops.mesh.primitive_cylinder_add(
        location=(x, y, base_z + 0.4 * scale),
        radius=0.12 * scale, depth=0.8 * scale)
    trunk = bpy.context.active_object
    trunk.name = "PineTrunk"
    trunk.data.materials.append(TRUNK)
    for i, (radius, zc, height) in enumerate(
            ((0.9, 1.2, 1.2), (0.65, 1.9, 1.0), (0.4, 2.5, 0.8))):
        bpy.ops.mesh.primitive_cone_add(
            vertices=8, location=(x, y, base_z + zc * scale),
            radius1=radius * scale, radius2=0.02, depth=height * scale)
        cone = bpy.context.active_object
        cone.name = "PineCone%d" % i
        cone.data.materials.append(PINE)


def build_scene():
    """The whole scene, in order: clear, terrain, cabin, pines,
    sun, sky, camera, render settings."""
    bpy.ops.object.select_all(action='SELECT')
    bpy.ops.object.delete(use_global=False)
    build_terrain()
    build_cabin()
    for x, y, scale in ((-6.0, 3.5, 1.0), (5.5, -4.5, 1.2),
                        (-4.5, -6.0, 0.9), (7.0, 4.0, 1.1)):
        add_pine(x, y, scale)
    sun_data = bpy.data.lights.new(name="SunsetSun", type='SUN')
    sun_data.energy = 3.0
    sun_data.color = (1.0, 0.55, 0.25)
    sun = bpy.data.objects.new("SunsetSun", sun_data)
    bpy.context.scene.collection.objects.link(sun)
    # Low sun: 12 degrees above the horizon, from the front-right,
    # so the door and the lit windows face the light.
    sun.rotation_euler = (math.radians(78.0), 0.0, math.radians(30.0))
    world = bpy.data.worlds.new(name="SunsetWorld")
    world.use_nodes = True
    bg = world.node_tree.nodes["Background"]
    bg.inputs["Color"].default_value = (0.98, 0.45, 0.18, 1.0)
    bg.inputs["Strength"].default_value = 1.0
    bpy.context.scene.world = world
    cam_data = bpy.data.cameras.new(name="Camera")
    cam_data.lens = 35.0
    cam = bpy.data.objects.new("Camera", cam_data)
    bpy.context.scene.collection.objects.link(cam)
    cam.location = (9.0, -9.0, 7.0)
    target = Vector((0.0, 0.0, GROUND_Z + 1.2)) - Vector(cam.location)
    cam.rotation_euler = target.to_track_quat('-Z', 'Y').to_euler()
    bpy.context.scene.camera = cam
    if bpy.context.scene.camera is None:
        raise RuntimeError("no camera in the scene — cannot render")
    scene = bpy.context.scene
    if bpy.app.version >= (5, 0, 0):
        scene.render.engine = 'BLENDER_EEVEE'
    elif bpy.app.version >= (4, 2, 0):
        scene.render.engine = 'BLENDER_EEVEE_NEXT'
    else:
        scene.render.engine = 'BLENDER_EEVEE'
    scene.render.resolution_x = 1280
    scene.render.resolution_y = 720
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'PNG'
    scene.render.filepath = "//cabin_sunset.png"


build_scene()
print("VYUK_BLENDER_SCENE_OK cabin=1 hill=1 sun=1 camera=1")
'''

#: The deliberate break (first draft / bad edit): one extra
#: letter in the cube operator. In real Blender this is
#: ``AttributeError`` (no such operator); under the STUB it is
#: the same, because the stub's op table is strict (§12,
#: entry 10). Everything else in the script is correct, so
#: the fix is exactly one line.
_BUGGY_OP_LINE = ("bpy.ops.mesh.primitive_cube_add"
                  "(location=location, scale=scale)")
CABIN_BUGGY = CABIN_SCRIPT.replace(
    _BUGGY_OP_LINE,
    "bpy.ops.mesh.primitive_cube_addd(location=location, scale=scale)")

#: A differently-broken script, for the stop-rule test: the
#: SPEC itself carries the typo, so every fix restores the
#: broken line and the run stays red — three attempts, then
#: halt-and-ask, exactly like Proof 2's broken spec.
SPEC_BROKEN = CABIN_SCRIPT.replace(
    _BUGGY_OP_LINE,
    "bpy.ops.mesh.primitive_cube_addd(location=location, scale=scale)")

#: A syntax-broken script, for the unmapped-failure test: no
#: AttributeError names an operator, so the fixer cannot map
#: it and the chain halts and asks with zero fix attempts.
CABIN_SYNTAX_BROKEN = CABIN_SCRIPT.replace(
    "GROUND_Z = hill_height(0.0, 0.0)",
    "GROUND_Z = hill_height(0.0 0.0)")


def write_proof_script(path=PROOF_SCRIPT_PATH):
    """Write the proof scene script to its stable /tmp path —
    the file the user runs in Blender. The test file's
    ``CABIN_SCRIPT`` is the source of truth; this is only the
    way it reaches the path the plan records."""
    Path(path).write_text(CABIN_SCRIPT, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# The recording bpy STUB — one source of truth, used twice: exec'd
# in-process for the direct call-shape check, and embedded in the
# STAND-IN file so the stand-in runs the script under the same
# stub. It is NOT Blender: it records the calls a script makes
# and refuses unknown operators. It proves call shape; it does
# not prove Blender accepts the script.
# ---------------------------------------------------------------------------

BPY_STUB_MODULE = '''"""Recording bpy STUB for VYUK Proof 3 — NOT Blender.

A minimal stand-in for the ``bpy`` module: attribute access
returns recording nodes, calls and assignments are logged,
and the operator surface (``bpy.ops``) is STRICT — an
operator outside ``KNOWN_OPS`` raises ``AttributeError``,
exactly like real Blender raises for an unknown operator
name. Everywhere else the stub is permissive (data, context,
node trees), because the script only reads or sets named
values there. ``mathutils.Vector`` is faked with just enough
shape for the camera aim (subtraction + ``to_track_quat``);
the fake's euler is a placeholder — the real math runs in
Blender, and the stub only proves the call happened.
"""

import sys
import types

_STUB_LOG = []

#: The bpy operator surface this stub models — exactly the
#: operators the proof script uses, nothing more. Deliberate:
#: a permissive recorder would accept any attribute and could
#: never catch the most characteristic Blender scripting bug
#: (a typo'd operator), so the stub is strict here (§12,
#: entry 10).
KNOWN_OPS = {
    "object": ("select_all", "delete"),
    "mesh": ("primitive_cube_add", "primitive_cone_add",
             "primitive_cylinder_add", "primitive_plane_add"),
    "render": ("render",),
}


class _Rec(object):
    """One node of the recording stub: every attribute is a
    child node, every call and assignment is logged."""

    def __init__(self, path, log):
        object.__setattr__(self, "_path", path)
        object.__setattr__(self, "_log", log)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return _Rec(self._path + "." + name, self._log)

    def __setattr__(self, name, value):
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        self._log.append(("set", self._path + "." + name, repr(value)))

    def __call__(self, *args, **kwargs):
        self._log.append(("call", self._path, args, kwargs))
        return _Rec(self._path + "()", self._log)

    def __getitem__(self, key):
        self._log.append(("get", self._path, key))
        return _Rec("%s[%r]" % (self._path, key), self._log)

    def __setitem__(self, key, value):
        self._log.append(("setitem", self._path, key, repr(value)))

    def __iter__(self):
        # The script never iterates a bpy collection; an empty
        # iterator keeps such an access from exploding the stub
        # while the access itself is still recorded.
        return iter(())

    def __ge__(self, other):
        return False

    def __gt__(self, other):
        return False

    def __le__(self, other):
        return False

    def __lt__(self, other):
        return False


class _OpsCategory(object):
    """One ``bpy.ops.<category>`` — strict about operator names."""

    def __init__(self, category, log):
        object.__setattr__(self, "_category", category)
        object.__setattr__(self, "_log", log)

    def __getattr__(self, name):
        known = KNOWN_OPS[self._category]
        if name not in known:
            raise AttributeError(
                "STUB: unknown bpy op 'bpy.ops.%s.%s' "
                "(this stub models: %s)"
                % (self._category, name, ", ".join(known)))
        return _Rec("bpy.ops.%s.%s" % (self._category, name),
                    self._log)


class _OpsRoot(object):
    """``bpy.ops`` — strict about category names."""

    def __init__(self, log):
        object.__setattr__(self, "_log", log)

    def __getattr__(self, name):
        if name not in KNOWN_OPS:
            raise AttributeError(
                "STUB: unknown bpy.ops category %r" % (name,))
        return _OpsCategory(name, self._log)


class _FakeVector(tuple):
    """Just enough of ``mathutils.Vector`` for the camera aim:
    subtraction and ``to_track_quat``. The euler is a
    placeholder — the stub proves the call, not the aim."""

    def __new__(cls, seq):
        return super(_FakeVector, cls).__new__(cls, tuple(seq))

    def __sub__(self, other):
        return _FakeVector(a - b for a, b in zip(self, other))

    def to_track_quat(self, track, up):
        _STUB_LOG.append(
            ("call", "mathutils.Vector.to_track_quat",
             (track, up), {}))
        return _FakeQuat()


class _FakeQuat(object):
    def to_euler(self):
        return (1.05, 0.0, 0.6)


def install_bpy_stub():
    """Install the recording ``bpy`` + ``mathutils`` fakes into
    ``sys.modules`` and return the call log. The caller must
    restore ``sys.modules`` afterwards (in-process use only);
    the STAND-IN process exits instead."""
    log = []
    globals()["_STUB_LOG"] = log
    bpy_mod = types.ModuleType("bpy")
    bpy_mod.data = _Rec("bpy.data", log)
    bpy_mod.context = _Rec("bpy.context", log)
    bpy_mod.ops = _OpsRoot(log)
    bpy_mod.app = _Rec("bpy.app", log)
    sys.modules["bpy"] = bpy_mod
    mathutils_mod = types.ModuleType("mathutils")
    mathutils_mod.Vector = _FakeVector
    sys.modules["mathutils"] = mathutils_mod
    return log
'''

# ---------------------------------------------------------------------------
# The Blender CLI STAND-IN — the stub module above plus this main.
# It honours Blender's CLI contract (exit code + render-output
# file) and nothing more. It is NOT Blender: it runs the target
# script under the recording stub and writes a minimal PNG
# placeholder where Blender would write the render.
# ---------------------------------------------------------------------------

STANDIN_MAIN = '''

def _write_minimal_png(path, width=128, height=72):
    """A minimal valid PNG — a vertical sunset gradient. It is
    a STAND-IN render output: it proves the stand-in wrote a
    file at the path Blender would write, not that Blender
    rendered anything. Pure stdlib (struct + zlib)."""
    import struct
    import zlib

    def chunk(kind, data):
        out = struct.pack(">I", len(data)) + kind + data
        out += struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        return out

    top = (58, 28, 84)
    horizon = (255, 122, 26)
    bottom = (24, 52, 22)
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        if y < height // 2:
            t = y / max(1, height // 2 - 1)
            rgb = tuple(round(top[i] + (horizon[i] - top[i]) * t)
                        for i in range(3))
        else:
            t = (y - height // 2) / max(1, height // 2 - 1)
            rgb = tuple(round(horizon[i] + (bottom[i] - horizon[i]) * t)
                        for i in range(3))
        for _x in range(width):
            raw.extend(rgb)
    png = (b"\\x89PNG\\r\\n\\x1a\\n"
           + chunk(b"IHDR",
                   struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(raw)))
           + chunk(b"IEND", b""))
    with open(path, "wb") as handle:
        handle.write(png)
    return len(png)


def _standin_main(argv):
    """Honour Blender's CLI contract, nothing more: success is
    exit 0 + the render-output file exists; failure is a
    nonzero exit + the error text, with NO render-output file
    (a stale one is removed, so a later check can never bless
    a previous run's file)."""
    import argparse
    import os
    import traceback

    parser = argparse.ArgumentParser(
        description="VYUK Proof 3 STAND-IN for Blender (not Blender).")
    parser.add_argument("--script", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)

    def _fail(code):
        try:
            os.remove(args.output)
        except OSError:
            pass
        return code

    try:
        with open(args.script, "r", encoding="utf-8") as handle:
            source = handle.read()
    except OSError as exc:
        print("STANDIN: cannot read script: %s" % exc)
        return _fail(2)
    try:
        code = compile(source, args.script, "exec")
    except SyntaxError:
        print("STANDIN: the script has a syntax error:")
        traceback.print_exc()
        return _fail(2)
    log = install_bpy_stub()
    try:
        exec(code, {"__name__": "__main__"})
    except Exception:
        print("STANDIN: the script failed under the bpy STUB:")
        traceback.print_exc()
        return _fail(1)
    size = _write_minimal_png(args.output)
    print("VYUK_STANDIN_RENDER_OK output=%s bytes=%d bpy_calls=%d"
          % (args.output, size, len(log)))
    return 0


if __name__ == "__main__":
    sys.exit(_standin_main(sys.argv[1:]))
'''

#: The whole stand-in file: the stub module plus its main.
#: One stub, one source of truth — the in-process check and
#: the stand-in cannot drift apart.
STANDIN_SCRIPT = BPY_STUB_MODULE + STANDIN_MAIN

#: The test command, in the log-file shape (§12, entry 7):
#: the stand-in writes its full output to ``blender-output.log``
#: (complete, re-readable, never truncated) and the shell
#: echoes the render's own exit code as its last line — the
#: shell's own "Exit code 0:" is the echo's, not Blender's,
#: and the funnel's ``ok`` is True even for a red run (L1),
#: so the ONLY truth the judge reads is ``VYUK_EXIT``.
_RUN_COMMAND = ("python3 blender_standin.py --script cabin_sunset.py "
                "--output cabin_sunset.png > blender-output.log 2>&1; "
                "echo VYUK_EXIT:$?")

_RENDER_NAME = "cabin_sunset.png"
_LOG_NAME = "blender-output.log"
_SCRIPT_NAME = "cabin_sunset.py"
_STANDIN_NAME = "blender_standin.py"

# ---------------------------------------------------------------------------
# The fixer's pure logic + the judge + the reads. The fixer is the
# headless stand-in for the brain: deterministic, and honest
# about it. It only ever restores a line the failure itself
# names, from the spec — a failure naming nothing it knows is
# a halt-and-ask, never a guessed edit.
# ---------------------------------------------------------------------------

_EXIT_RE = re.compile(r"VYUK_EXIT:(\d+)")
_OP_ERR_RE = re.compile(
    r"unknown bpy op '[\w.]*\.(\w+)'|no attribute '(\w+)'")
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _judge_run_text(text):
    """Green / red / halt from a run's result text.

    The ONLY truth is the echoed ``VYUK_EXIT`` code: the
    funnel's ``ok`` is True even when the render fails (L1),
    and the shell's own "Exit code 0:" is the echo's exit,
    not Blender's. A run with no exit code at all is a halt,
    never a guess: the command never really ran.
    """
    match = _EXIT_RE.search(text or "")
    if not match:
        return ("halt",
                "the render run returned no exit code, so I can't "
                "tell whether the render happened — I stopped rather "
                "than claim a result I did not read.")
    if match.group(1) == "0":
        return ("green", "the render run exited 0")
    return ("red", "the render run failed (exit %s)" % match.group(1))


def _parse_blender_log(text):
    """The failure out of a Blender log: what kind, and — for
    an operator error — which operator name the failure names."""
    text = text or ""
    if "VYUK_BLENDER_SCENE_OK" in text:
        return {"scene_ok": True}
    match = _OP_ERR_RE.search(text)
    if match:
        return {"error_kind": "attribute",
                "bad_op": match.group(1) or match.group(2)}
    if "SyntaxError" in text:
        return {"error_kind": "syntax"}
    if "Traceback" in text:
        return {"error_kind": "other"}
    return {"error_kind": "none"}


def _read_blender_log(state):
    """The read step: the failure text out of the Blender log
    file on disk — the full log, never truncated, never from
    memory."""
    path = os.path.join(state["work_dir"], _LOG_NAME)
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        return {"ok": False,
                "reason": "the Blender log could not be read (%s)" % exc}
    parsed = _parse_blender_log(text)
    if parsed.get("error_kind") == "none" and not parsed.get("scene_ok"):
        return {"ok": False,
                "reason": "the Blender log has no failure I can "
                          "read — I stopped rather than guess what "
                          "failed."}
    return {"ok": True, **parsed}


def _read_script_file(args):
    """The read step: the script file back from disk, so the fix
    is computed from the file's actual current bytes, never
    from a remembered copy."""
    path = str(args.get("path") or "")
    try:
        content = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        return {"ok": False,
                "reason": "the script file could not be read (%s)" % exc}
    return {"ok": True, "path": path, "content": content}


def _check_render(state):
    """The verify read: the render file exists, is a PNG, and
    the script printed its completion marker into the log.
    Headless this checks the STAND-IN's placeholder — the
    ``standin`` flag says so in the result, so no caller can
    mistake it for a real Blender render."""
    render_path = os.path.join(state["work_dir"], _RENDER_NAME)
    log_path = os.path.join(state["work_dir"], _LOG_NAME)
    try:
        data = Path(render_path).read_bytes()
    except OSError as exc:
        return {"ok": False,
                "reason": "the render file could not be read (%s)" % exc}
    if not data.startswith(_PNG_MAGIC):
        return {"ok": False,
                "reason": "the render file is not a PNG"}
    try:
        log_text = Path(log_path).read_text(encoding="utf-8",
                                            errors="replace")
    except OSError:
        log_text = ""
    if "VYUK_BLENDER_SCENE_OK" not in log_text:
        return {"ok": False,
                "reason": "the Blender script never printed its "
                          "completion marker"}
    return {"ok": True, "bytes": len(data), "scene_ok": True,
            "standin": "VYUK_STANDIN_RENDER_OK" in log_text}


def _fix_from_failure(state):
    """The fix, from the failure just read: an operator error
    names the bad operator; the bad line is found in the
    script, the function it lives in is found, and the spec's
    line in the same function sharing the longest leading text
    with the bad line replaces it (the typo differs at the
    tail of one identifier, so the shared prefix is long).
    Returns ``(new_source, detail)`` or ``(None, "")`` when
    the failure names nothing the fixer knows — which is a
    halt-and-ask, never a guessed edit. When the spec itself
    carries the typo, the replacement restores the broken
    line and the next run stays red — that is the stop rule's
    fuel, not a fixer bug."""
    failure = state.get("failure") or {}
    script = (state.get("script_file") or {}).get("content") or ""
    spec = state.get("spec_script") or ""
    bad_op = failure.get("bad_op")
    if failure.get("error_kind") != "attribute" or not bad_op:
        return None, ""
    lines = script.splitlines()
    bad_idx = next((i for i, line in enumerate(lines)
                    if bad_op in line), None)
    if bad_idx is None:
        return None, ""
    func = None
    for line in reversed(lines[:bad_idx + 1]):
        match = re.match(r"def (\w+)\(", line)
        if match:
            func = match.group(1)
            break
    if func is None:
        return None, ""
    spec_lines = spec.splitlines()
    in_func = False
    best = None
    best_len = 0
    for line in spec_lines:
        match = re.match(r"def (\w+)\(", line)
        if match:
            in_func = (match.group(1) == func)
            continue
        if not in_func or "bpy.ops" not in line:
            continue
        common = 0
        for a, b in zip(lines[bad_idx].strip(), line.strip()):
            if a != b:
                break
            common += 1
        if common > best_len:
            best_len = common
            best = line
    if best is None or best_len < 20:
        return None, ""
    patched = lines[:]
    patched[bad_idx] = best
    return ("\n".join(patched) + "\n",
            "line %d in %s" % (bad_idx + 1, func))


def _judge_run(state):
    """The judge (builder glue, not a tool call): the run's
    stored result text decides green / red / halt."""
    result = (state.get("last_run") or {}).get("result") or ""
    return _judge_run_text(result)


def _make_blender_builder(state):
    """The loop's step builder for ``live_chain()`` — a phase
    machine, like the game driver's turn builder and Proof 2's
    build builder: write script -> write stand-in -> run ->
    judge -> (read log -> read script -> fix -> run)* ->
    verify render -> done. The judge is builder glue; every
    effectful step goes through the funnel executor; every
    read resolves through the driver's reads table. The stop
    rule lives here: after ``max_fix_attempts`` red runs the
    builder returns a halt that asks the user, and no further
    fix is built. The render time is the STAND-IN's time: it
    is recorded under its own stage (``render_ms``) and
    reported separately, never folded into the iteration
    budget (§4e)."""
    def builder(_state):
        now = time.monotonic()
        prev = state.pop("_prev", None)
        if prev is not None:
            step_name, stage, started = prev
            state["_step_log"].append({
                "step": step_name, "stage": stage,
                "ms": round((now - started) * 1000.0, 1)})
        phase = state.get("_phase", "write_script")
        work = state["work_dir"]
        if phase == "write_script":
            state["_phase"] = "write_standin"
            state["_prev"] = ("write cabin_sunset.py", "write_ms", now)
            return {"tool": "write_file",
                    "args": {"filepath": os.path.join(work, _SCRIPT_NAME),
                             "content": state["draft_script"]},
                    "verify": {"kind": "ok"},
                    "store_as": "write_script",
                    "detail": "write the Blender scene script (draft)"}
        if phase == "write_standin":
            state["_phase"] = "run"
            state["_prev"] = ("write blender_standin.py", "write_ms", now)
            return {"tool": "write_file",
                    "args": {"filepath": os.path.join(work, _STANDIN_NAME),
                             "content": STANDIN_SCRIPT},
                    "verify": {"kind": "ok"},
                    "store_as": "write_standin",
                    "detail": "write the Blender CLI STAND-IN "
                              "(not Blender)"}
        if phase == "run":
            state["_phase"] = "judge"
            state["_prev"] = ("run blender (STAND-IN)", "render_ms", now)
            return {"tool": "run_command",
                    "args": {"command": _RUN_COMMAND,
                             "confirm": True,
                             "working_directory": work},
                    "verify": {"kind": "ok"},
                    "store_as": "last_run",
                    "detail": ("run the script in Blender (STAND-IN): "
                               "exit code + render-output file")}
        if phase == "judge":
            verdict, detail = _judge_run(state)
            state["judgements"].append({
                "iteration": state["fix_attempts"],
                "verdict": verdict, "detail": detail})
            if verdict == "green":
                state["_phase"] = "verify_render"
                state["_prev"] = ("verify render", "verify_ms", now)
                return {"read": "check_render", "args": {},
                        "verify": {"kind": "field_equals",
                                   "field": "ok", "value": True},
                        "store_as": "render_check",
                        "detail": ("verify the render file exists, is "
                                   "a PNG, and the script completed")}
            if verdict == "halt":
                return {"halt": detail}
            if state["fix_attempts"] >= state["max_fix_attempts"]:
                return {"halt": (
                    "I tried %d fixes and the render is still failing "
                    "(%s), so I stopped and am asking you instead "
                    "of looping forever."
                    % (state["max_fix_attempts"], detail))}
            state["_phase"] = "read_log"
            state["_prev"] = ("read blender log", "read_ms", now)
            return {"read": "read_blender_log", "args": {},
                    "verify": {"kind": "field_equals",
                               "field": "ok", "value": True},
                    "store_as": "failure",
                    "detail": "read the failure out of "
                              "blender-output.log"}
        if phase == "read_log":
            state["_phase"] = "read_script"
            state["_prev"] = ("read cabin_sunset.py", "read_ms", now)
            return {"read": "read_script_file",
                    "args": {"path": os.path.join(work, _SCRIPT_NAME)},
                    "verify": {"kind": "field_equals",
                               "field": "ok", "value": True},
                    "store_as": "script_file",
                    "detail": ("read cabin_sunset.py back from disk "
                               "before fixing it")}
        if phase == "read_script":
            patched, detail = _fix_from_failure(state)
            if patched is None:
                return {"halt": (
                    "I read the failure but I can't tell which line "
                    "of the Blender script it points at, so I stopped "
                    "and am asking you instead of guessing a fix.")}
            state["fix_attempts"] += 1
            state["_phase"] = "run"
            state["_prev"] = ("fix script", "fix_ms", now)
            return {"tool": "write_file",
                    "args": {"filepath": os.path.join(work, _SCRIPT_NAME),
                             "content": patched},
                    "verify": {"kind": "ok"},
                    "store_as": "last_fix",
                    "detail": ("fix the Blender script (%s; attempt "
                               "%d of %d)"
                               % (detail, state["fix_attempts"],
                                  state["max_fix_attempts"]))}
        # phase == "verify_render": the render check has landed.
        return None

    return builder


def _iterations_from_log(step_log):
    """Split the builder's step log into fix iterations at each
    run step: iteration 0 is write + first run, each later
    iteration is read + fix + run. A trailing slice with no run
    step is the post-loop verify, not an iteration."""
    iterations = []
    current = []
    for entry in step_log:
        current.append(entry)
        if entry["step"] == "run blender (STAND-IN)":
            iterations.append(current)
            current = []
    return iterations


def _p95(values):
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = max(0, min(len(ordered) - 1, int(0.95 * len(ordered))))
    return float(ordered[index])


def _exec_with_stub(source):
    """Exec ``source`` with the recording bpy stub installed.
    Returns ``(log, stdout)``. Restores ``sys.modules``
    afterwards — the stub never leaks into the test process."""
    namespace = {}
    exec(BPY_STUB_MODULE, namespace)
    previous = {name: sys.modules.get(name)
                for name in ("bpy", "mathutils")}
    log = namespace["install_bpy_stub"]()
    buffer = io.StringIO()
    try:
        with contextlib.redirect_stdout(buffer):
            exec(compile(source, "<proof3>", "exec"),
                 {"__name__": "__main__"})
    finally:
        for name, mod in previous.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
    return log, buffer.getvalue()


def _calls(log, path):
    return [e for e in log if e[0] == "call" and e[1] == path]


def _sets(log, path_suffix):
    return [e for e in log
            if e[0] == "set" and e[1].endswith(path_suffix)]


class _BlenderLoopMixin:
    """One scratch dir per test, in a fresh /tmp dir; the
    approving confirm handler is the test standing in for the
    human confirm, and the executor confines every call to the
    scratch dir before the real funnel ever sees it."""

    def setUp(self):
        super().setUp()
        self._tmpdir = tempfile.mkdtemp(prefix="vyuk-proof-3-")
        self._work_dir = os.path.join(self._tmpdir, "blender-proof")
        os.makedirs(self._work_dir, exist_ok=True)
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
                if not (command.startswith("python3 blender_standin.py")
                        or command.startswith("python3 -c")):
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

    def _new_state(self, *, draft_script, spec_script=None,
                   phase="write_script"):
        return {
            "request": VOICE_COMMAND,
            "work_dir": self._work_dir,
            "spec_script": spec_script if spec_script is not None
                         else CABIN_SCRIPT,
            "draft_script": draft_script,
            "fix_attempts": 0,
            "max_fix_attempts": MAX_FIX_ATTEMPTS,
            "judgements": [],
            "_step_log": [],
            "_phase": phase,
            "stop_requested": False,
            "stop_after_run": False,
        }

    def _run_loop(self, state):
        builder = _make_blender_builder(state)
        reads = {"read_blender_log":
                 lambda args: _read_blender_log(state),
                 "read_script_file":
                 lambda args: _read_script_file(args),
                 "check_render": lambda args: _check_render(state)}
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
        """§4e: <= 90 s per iteration (p95), VYUK's own steps
        only — the render step's time is the STAND-IN's time
        and is reported separately, never folded into the
        totals. Returns ``(totals, render_ms)`` for the record."""
        iterations = _iterations_from_log(state["_step_log"])
        totals = [round(sum(e["ms"] for e in it
                            if e["stage"] != "render_ms"), 1)
                  for it in iterations]
        render_ms = [round(sum(e["ms"] for e in it
                               if e["stage"] == "render_ms"), 1)
                     for it in iterations]
        self.assertTrue(totals, "no fix iteration was recorded")
        self.assertLessEqual(
            _p95(totals), ITERATION_BUDGET_MS,
            "p95 iteration %s ms over the 90 s budget (totals %s)"
            % (_p95(totals), totals))
        return totals, render_ms


class TestCabinScriptValidity(unittest.TestCase):
    def test_script_parses_and_compiles(self):
        tree = ast.parse(CABIN_SCRIPT)
        self.assertTrue(tree.body)
        compile(CABIN_SCRIPT, "<cabin_sunset>", "exec")

    def test_script_call_shape_via_stub(self):
        # The STUB check: the script executes cleanly against
        # the recording stub and makes exactly the bpy calls
        # the scene needs. This proves call shape — it does NOT
        # prove Blender accepts the script.
        log, stdout = _exec_with_stub(CABIN_SCRIPT)
        self.assertIn("VYUK_BLENDER_SCENE_OK", stdout)
        self.assertEqual(len(_calls(log, "bpy.ops.object.select_all")), 1)
        self.assertEqual(len(_calls(log, "bpy.ops.object.delete")), 1)
        # Walls + door + 2 front windows + side window + chimney.
        self.assertEqual(
            len(_calls(log, "bpy.ops.mesh.primitive_cube_add")), 6)
        # 4 pines x 3 tiers of cones; 4 trunks.
        self.assertEqual(
            len(_calls(log, "bpy.ops.mesh.primitive_cone_add")), 12)
        self.assertEqual(
            len(_calls(log, "bpy.ops.mesh.primitive_cylinder_add")), 4)
        materials = _calls(log, "bpy.data.materials.new")
        self.assertEqual(len(materials), 8)
        self.assertEqual(
            sorted(call[3]["name"] for call in materials),
            ["CabinWood", "ChimneyStone", "Door", "Grass", "Pine",
             "Roof", "Trunk", "WindowLit"])
        # Every material sets a Base Color; exactly one sets
        # an emission (the lit windows).
        self.assertEqual(
            len(_sets(log, "inputs['Base Color'].default_value")), 8)
        self.assertEqual(
            len(_sets(log, "inputs['Emission Color'].default_value")), 1)
        self.assertEqual(
            len(_sets(log, "inputs['Emission Strength'].default_value")),
            1)
        sun = _calls(log, "bpy.data.lights.new")
        self.assertEqual(len(sun), 1)
        self.assertEqual(sun[0][3].get("type"), "SUN")
        self.assertEqual(len(_calls(log, "bpy.data.cameras.new")), 1)
        self.assertEqual(len(_calls(log, "bpy.data.worlds.new")), 1)
        aim = _calls(log, "mathutils.Vector.to_track_quat")
        self.assertEqual(len(aim), 1)
        self.assertEqual(aim[0][2], ("-Z", "Y"))
        engine = _sets(log, "scene.render.engine")
        self.assertEqual(len(engine), 1)
        self.assertIn(engine[0][2],
                      ("'BLENDER_EEVEE'", "'BLENDER_EEVEE_NEXT'"))
        resolution = _sets(log, "scene.render.resolution_x")
        self.assertEqual(resolution[0][2], "1280")
        self.assertEqual(
            _sets(log, "scene.render.resolution_y")[0][2], "720")
        filepath = _sets(log, "scene.render.filepath")
        self.assertEqual(len(filepath), 1)
        self.assertIn("cabin_sunset.png", filepath[0][2])
        self.assertTrue(_sets(log, "scene.camera"),
                        "the script must set the scene camera")
        # Terrain: a 25x25 grid (625 verts, 576 faces); roof: a
        # 6-vertex prism with 5 faces.
        from_pydata = _calls(log, "bpy.data.meshes.new().from_pydata")
        self.assertEqual(len(from_pydata), 2)
        sizes = sorted((len(call[2][0]), len(call[2][2]))
                       for call in from_pydata)
        self.assertEqual(sizes, [(6, 5), (625, 576)])

    def test_stub_rejects_an_unknown_operator(self):
        # §12, entry 10: the stub is strict about operators, so
        # the most characteristic Blender bug — a typo'd op —
        # fails here the way it fails in real Blender.
        with self.assertRaises(AttributeError) as caught:
            _exec_with_stub(
                "import bpy\n"
                "bpy.ops.mesh.primitive_cube_addd(location=(0, 0, 0))\n")
        self.assertIn("primitive_cube_addd", str(caught.exception))

    def test_buggy_script_fails_under_stub(self):
        with self.assertRaises(AttributeError) as caught:
            _exec_with_stub(CABIN_BUGGY)
        self.assertIn("primitive_cube_addd", str(caught.exception))

    def test_proof_script_artifact_matches(self):
        # The stable /tmp file is generated from CABIN_SCRIPT;
        # if it exists it must agree with the source of truth.
        # If /tmp was wiped it is skipped, not failed — the
        # file is regenerable from this module.
        path = Path(PROOF_SCRIPT_PATH)
        if not path.is_file():
            self.skipTest("no /tmp proof script artifact to compare")
        self.assertEqual(path.read_text(encoding="utf-8"), CABIN_SCRIPT)


class TestStandinContract(unittest.TestCase):
    def test_standin_honours_the_blender_cli_contract(self):
        # Direct subprocess check of the STAND-IN (not through
        # the funnel): exit 0 + a render file on success,
        # nonzero exit + no render file on failure — the same
        # contract real Blender's CLI honours.
        tmpdir = tempfile.mkdtemp(prefix="vyuk-proof-3-standin-")
        try:
            work = Path(tmpdir)
            (work / _STANDIN_NAME).write_text(
                STANDIN_SCRIPT, encoding="utf-8")
            (work / _SCRIPT_NAME).write_text(
                CABIN_SCRIPT, encoding="utf-8")
            good = subprocess.run(
                [sys.executable, _STANDIN_NAME,
                 "--script", _SCRIPT_NAME,
                 "--output", _RENDER_NAME],
                cwd=str(work), capture_output=True, text=True)
            self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
            self.assertIn("VYUK_STANDIN_RENDER_OK", good.stdout)
            self.assertIn("VYUK_BLENDER_SCENE_OK", good.stdout)
            render = work / _RENDER_NAME
            self.assertTrue(render.is_file())
            data = render.read_bytes()
            self.assertTrue(data.startswith(_PNG_MAGIC))
            width = int.from_bytes(data[16:20], "big")
            height = int.from_bytes(data[20:24], "big")
            self.assertEqual((width, height), (128, 72))
            (work / _SCRIPT_NAME).write_text(
                CABIN_BUGGY, encoding="utf-8")
            bad = subprocess.run(
                [sys.executable, _STANDIN_NAME,
                 "--script", _SCRIPT_NAME,
                 "--output", _RENDER_NAME],
                cwd=str(work), capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("primitive_cube_addd",
                          bad.stdout + bad.stderr)
            self.assertFalse(render.exists(),
                             "a failed run must leave no render file")
            (work / _SCRIPT_NAME).write_text(
                CABIN_SYNTAX_BROKEN, encoding="utf-8")
            broken = subprocess.run(
                [sys.executable, _STANDIN_NAME,
                 "--script", _SCRIPT_NAME,
                 "--output", _RENDER_NAME],
                cwd=str(work), capture_output=True, text=True)
            self.assertNotEqual(broken.returncode, 0)
            self.assertIn("SyntaxError", broken.stdout + broken.stderr)
            self.assertFalse(render.exists())
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


class TestBlenderProofLoop(_BlenderLoopMixin, unittest.TestCase):
    def test_green_path_first_try(self):
        # The baseline: a correct first draft writes, runs
        # green, and verifies — write -> run -> judge -> verify,
        # through live_chain only, no fix needed.
        state = self._new_state(draft_script=CABIN_SCRIPT)
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result)
        self.assertEqual(state["judgements"],
                         [{"iteration": 0, "verdict": "green",
                           "detail": "the render run exited 0"}])
        script_path = os.path.join(self._work_dir, _SCRIPT_NAME)
        self.assertEqual(Path(script_path).read_text(), CABIN_SCRIPT)
        render_path = os.path.join(self._work_dir, _RENDER_NAME)
        self.assertTrue(Path(render_path).read_bytes().startswith(
            _PNG_MAGIC))
        self.assertTrue((state.get("render_check") or {}).get("standin"),
                        "the render is the STAND-IN's placeholder — "
                        "the check must say so")
        kinds = [(e["kind"], e["name"])
                 for e in result.step_results]
        self.assertEqual(
            kinds,
            [("tool", "write_file"), ("tool", "write_file"),
             ("tool", "run_command"), ("read", "check_render")])
        self.assertTrue(all(e["verified"] for e in result.step_results))
        totals, render_ms = self._assert_budgets(state)
        self.assertEqual(len(totals), 1, totals)

    def test_fix_loop_repairs_the_deliberate_break(self):
        # The proof: the first draft ships with the typo'd
        # operator. The run goes red, the chain reads the
        # failure out of the log, fixes the line the failure
        # names, re-runs green, and verifies the render.
        state = self._new_state(draft_script=CABIN_BUGGY)
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result)
        self.assertEqual(state["fix_attempts"], 1)
        self.assertEqual(
            [j["verdict"] for j in state["judgements"]],
            ["red", "green"])
        self.assertEqual(
            (state.get("failure") or {}).get("bad_op"),
            "primitive_cube_addd")
        self.assertEqual(
            (state.get("failure") or {}).get("error_kind"),
            "attribute")
        script_path = os.path.join(self._work_dir, _SCRIPT_NAME)
        self.assertEqual(Path(script_path).read_text(), CABIN_SCRIPT)
        self.assertTrue(
            Path(os.path.join(self._work_dir,
                              _RENDER_NAME)).is_file())
        names = [(e["kind"], e["name"]) for e in result.step_results]
        self.assertEqual(
            names,
            [("tool", "write_file"), ("tool", "write_file"),
             ("tool", "run_command"), ("read", "read_blender_log"),
             ("read", "read_script_file"), ("tool", "write_file"),
             ("tool", "run_command"), ("read", "check_render")])
        self.assertTrue(all(e["verified"] for e in result.step_results))
        fix_step = result.step_results[5]
        self.assertIn("line", fix_step.get("detail") or "")
        self.assertIn("add_box", fix_step.get("detail") or "")
        totals, render_ms = self._assert_budgets(state)
        self.assertEqual(len(totals), 2, totals)

    def test_break_after_green_then_fix(self):
        # The task's literal shape: render green first, break
        # the script afterwards with a bad edit, then a second
        # loop repairs it green.
        state = self._new_state(draft_script=CABIN_SCRIPT)
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result)
        script_path = os.path.join(self._work_dir, _SCRIPT_NAME)
        broke = self._executor(state)(
            "write_file", {"filepath": script_path,
                           "content": CABIN_BUGGY})
        self.assertTrue(broke["ok"], broke)
        self.assertIn("primitive_cube_addd",
                      Path(script_path).read_text())
        state2 = self._new_state(draft_script=CABIN_SCRIPT,
                                 phase="run")
        result2 = self._run_loop(state2)
        self.assertEqual(result2.status, "completed", result2)
        self.assertEqual(state2["fix_attempts"], 1)
        self.assertEqual(
            [j["verdict"] for j in state2["judgements"]],
            ["red", "green"])
        self.assertEqual(Path(script_path).read_text(), CABIN_SCRIPT)
        self._assert_budgets(state2)

    def test_stop_rule_halts_after_three_failed_fixes(self):
        # The spec itself is wrong: every fix restores the
        # typo'd line and the run stays red. Three attempts,
        # then halt-and-ask — no fourth fix, no render, no
        # infinite loop.
        state = self._new_state(draft_script=CABIN_BUGGY,
                                spec_script=SPEC_BROKEN)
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
                and (e.get("detail") or "").startswith(
                    "run the script")]
        self.assertEqual(len(runs), 4)
        fixes = [e for e in result.step_results
                 if (e.get("detail") or "").startswith(
                     "fix the Blender script")]
        self.assertEqual(len(fixes), 3)
        self.assertFalse(
            Path(os.path.join(self._work_dir,
                              _RENDER_NAME)).exists(),
            "a loop that never went green must leave no render file")
        self.assertIn("primitive_cube_addd",
                      Path(os.path.join(self._work_dir,
                                       _SCRIPT_NAME)).read_text())

    def test_stop_word_mid_loop_halts(self):
        # "stop", arriving after the first run: the chain halts
        # at its next step boundary — no judge, no fix, no
        # verify, nothing further sent.
        state = self._new_state(draft_script=CABIN_SCRIPT)
        state["stop_after_run"] = True
        result = self._run_loop(state)
        self.assertEqual(result.status, "halted", result)
        self.assertIn("stopped by the user", result.reason)
        self.assertEqual(result.steps_completed, 3)
        self.assertEqual(state["fix_attempts"], 0)
        self.assertEqual(state["judgements"], [])
        # The first run was green and wrote its render file before
        # the stop arrived — that file is the completed run's,
        # not a step taken after the stop: nothing after step 3
        # ran, so no fix and no verify happened.
        self.assertTrue(
            Path(os.path.join(self._work_dir,
                              _RENDER_NAME)).exists())

    def test_timings_meet_the_budget(self):
        state = self._new_state(draft_script=CABIN_BUGGY)
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result)
        totals, render_ms = self._assert_budgets(state)
        p50 = statistics.median(totals)
        p95 = _p95(totals)
        # The proof-run record, in the test output as well as
        # the plan: honest headless numbers, labelled as
        # headless — never presented as the Windows numbers.
        # The render times are the STAND-IN's, reported
        # separately, exactly as §4e requires.
        print(f"\n[proof 3 headless] {VOICE_COMMAND!r}: "
              f"{len(totals)} iteration(s), VYUK-step totals "
              f"{[f'{t:.0f} ms' for t in totals]}; "
              f"p50 {p50:.0f} ms, p95 {p95:.0f} ms "
              f"(budget 90,000 ms/iteration); stand-in render "
              f"{[f'{t:.0f} ms' for t in render_ms]} "
              f"(reported separately); full loop "
              f"{state['_wall_ms']:.0f} ms")


class TestBlenderProofHonesty(_BlenderLoopMixin, unittest.TestCase):
    def test_no_blender_on_this_machine(self):
        # The honest gap, pinned: Blender is NOT installed in
        # this lab, so no test here can claim a real render.
        # If Blender ever appears on this box, this test fails
        # on purpose — the proof must then be re-run against
        # the real thing instead of the stand-in.
        self.assertIsNone(
            shutil.which("blender"),
            "Blender is installed here now — the stand-in proof "
            "is obsolete and must be replaced by a real run")

    def test_funnel_ok_lies_about_a_red_run(self):
        # L1, pinned where it bites the fix loop: the funnel
        # reports ok True for a shell that exits 3, because a
        # non-raising handler return is a "success". The chain
        # never treats ok as green — the judge reads the echoed
        # exit code. This test pins the workaround; fixing L1
        # itself is debug-sweep territory, not this proof.
        result = self._executor(self._new_state(
            draft_script=CABIN_SCRIPT))(
                "run_command",
                {"command": "python3 -c \"import sys; sys.exit(3)\"",
                 "confirm": True,
                 "working_directory": self._work_dir})
        self.assertTrue(result["ok"], result)
        self.assertIn("Exit code 3:", result["result"])
        verdict, _detail = _judge_run_text(
            "Exit code 0:\nVYUK_EXIT:3")
        self.assertEqual(verdict, "red")
        self.assertEqual(_judge_run_text(
            "Exit code 3:\n(no output)")[0], "halt")

    def test_unmapped_failure_halts_and_asks(self):
        # A syntax error names no operator and no line: the
        # fixer cannot map it, so the chain halts and asks with
        # zero fix attempts — it never guesses an edit.
        state = self._new_state(draft_script=CABIN_SYNTAX_BROKEN)
        result = self._run_loop(state)
        self.assertEqual(result.status, "halted", result)
        self.assertIn("can't tell which line", result.reason)
        self.assertEqual(state["fix_attempts"], 0)
        self.assertEqual(
            (state.get("failure") or {}).get("error_kind"), "syntax")
        self.assertFalse(
            Path(os.path.join(self._work_dir,
                              _RENDER_NAME)).exists())

    def test_parse_blender_log(self):
        self.assertEqual(
            _parse_blender_log(
                "STANDIN: the script failed under the bpy STUB:\n"
                "AttributeError: STUB: unknown bpy op "
                "'bpy.ops.mesh.primitive_cube_addd'\n"),
            {"error_kind": "attribute",
             "bad_op": "primitive_cube_addd"})
        self.assertEqual(
            _parse_blender_log("VYUK_BLENDER_SCENE_OK cabin=1 hill=1 "
                               "sun=1 camera=1"),
            {"scene_ok": True})
        self.assertEqual(
            _parse_blender_log("Traceback (most recent call last):\n"
                               "  File \"x\", line 1\nSyntaxError: "
                               "invalid syntax"),
            {"error_kind": "syntax"})


if __name__ == "__main__":
    unittest.main()
