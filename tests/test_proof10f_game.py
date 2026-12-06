"""Phase 10, item 10f — Proof 4: build-a-game, then playtest it
(plan §6/§10d; game plan §5b).

The LIVE proof can only happen on the user's real Windows PC,
by voice alone, with Godot 4.x + export templates installed —
which this Linux lab does not have. So this file proves the
loop headlessly instead — and says so in every test name and
docstring. What is REAL: the Godot project files (a real
``project.godot``, real GDScript ``player.gd`` against the
documented Godot 4.x API, real ``.tscn`` scene text generated
from the level layouts); the file tool (``write_file``) and the
shell (``run_command``) go through the REAL funnel executor
over the live registry, with the test's approving confirm
handler standing in for the human confirm; the files land on
a real disk in a real scratch dir under ``/tmp``; the local
git commit is a real commit (no push, ever). What is
SIMULATED: Godot itself, and the brain. The Godot CLI is a
STAND-IN (``GODOT_STANDIN`` — labelled STAND-IN in every
docstring): it honours Godot's CLI contract (exit code + the
artefact the flag promises: ``--check-only`` exit code,
``--import`` cache, ``--export-release`` exe + ``.pck``,
``--main-pack --quit-after`` clean quit) and its
``--check-only`` is strict about the method table the way
Proof 3's bpy stub was strict about operators — a typo'd
``move_and_slide`` fails here the way it fails in real
Godot. The playtest is a SIM (``sim_play_key`` — labelled SIM
in every docstring): a tiny deterministic 1-D platformer
whose layouts are the SAME data the ``.tscn`` files were
generated from, so the builder already knows the game (plan
§10d: calibration is a lookup, not a guess). The step builder
is the ``profile_builder`` profile as data (``GAME_PROFILE``)
— the decide step is a deterministic lookup from the known
layout, standing in for the brain. A real brain's fix
judgement, a real Godot export, and real timed jumps are NOT
proven here; the live field check proves those.

- full loop: scaffold -> check-only -> import -> export ->
  smoke-run -> local commit -> playtest (3 levels) -> verdict
  names levels reached; the deliberate break (a typo'd
  ``move_and_slide``) goes red, is read, fixed in 1 attempt,
  and re-runs green.
- break-after-green: a green game is broken afterwards by a
  bad edit, and a second loop repairs it green.
- stop rule: when the spec itself is wrong, three fix
  attempts all stay red and the chain halts and asks the user
  instead of looping forever (N=3, plan §4f).
- stop word mid-playtest: no further input is sent to the
  game after "stop".
- honesty pins: Godot is absent on this machine (pinned);
  the exe/pck are the STAND-IN's marker files, not a Godot
  export (pinned); the funnel reports ``ok True`` for a red
  run (L1 — the judge reads the echoed exit code, never
  ``ok``); the playtest input is the SIM, not SendInput — the
  real input channel (scancode SendInput via the existing
  tools) is unproven for a real-time game and the field check
  must prove it.

Budgets (plan §10d, ESTIMATES): Part A first pass ~15-35 s
VYUK vs ~30-150 s app; playtest turn ~0.3-1 s VYUK (<= 1,000
ms p95 per turn) + ~0.1-0.3 s app; full playtest (3 levels,
~100 moves) ~30-100 s of turns. Headless, the stand-in's
time is recorded under its own stage (``app_ms``) and
excluded from the VYUK totals, so the budget assertions
cover VYUK's own steps only — exactly as §10d defines the
split. Every latency number in this file is MEASURED on this
Linux lab box, headless, and is NOT a Windows number.
"""

import json
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import confirm_gate  # noqa: E402
from core.brain.teach import live_chain, profile_builder  # noqa: E402
from core.funnel.tools_handlers import reset_tool_budget  # noqa: E402
from core.w8_wiring_funnel import funnel_tool_executor  # noqa: E402


def setUpModule():
    reset_tool_budget()


def tearDownModule():
    reset_tool_budget()

VOICE_COMMAND = ("build me a 2D platformer with three levels — "
                 "and then playtest it yourself")

MAX_FIX_ATTEMPTS = 3
MAX_MOVES = 200

#: §10d: playtest turn <= 1,000 ms p95 (VYUK steps only).
TURN_BUDGET_MS = 1000.0
#: §10d: Part A fix iteration <= 60 s (VYUK steps only).
ITERATION_BUDGET_MS = 60000.0

# ---------------------------------------------------------------------------
# The game itself — real Godot 4.x files. The levels are DATA
# (ground segments + goal x); the .tscn text is generated from
# the same data the playtest SIM reads, so the builder knows
# the game by construction (plan §10d: calibration is a
# lookup, not a guess). Wide platforms, forgiving jumps, no
# enemies needing fast reactions — the game is designed to be
# playable slowly, which is the honest scope for the chain's
# first playtest.
# ---------------------------------------------------------------------------

LEVELS = [
    {"name": "Level 1 — first steps",
     "ground": [(0, 100), (140, 300)], "goal_x": 280},
    {"name": "Level 2 — two gaps",
     "ground": [(0, 80), (120, 200), (240, 360)], "goal_x": 340},
    {"name": "Level 3 — the long jump",
     "ground": [(0, 60), (100, 180), (220, 400)], "goal_x": 380},
]

STEP_PX = 20


def _on_ground(level, x):
    return any(lo <= x <= hi for lo, hi in level["ground"])


def _level_tscn(index, level):
    lines = ['[gd_scene load_steps=2 format=3 uid="uid://vyuk10flevel%d"]'
             % (index + 1),
             "",
             '[ext_resource type="Script" path="res://player.gd" id="1"]',
             ""]
    lines.append('[node name="Level%d" type="Node2D"]' % (index + 1))
    for i, (lo, hi) in enumerate(level["ground"]):
        cx = (lo + hi) / 2.0
        lines.append('[node name="Ground%d" type="StaticBody2D" '
                     'parent="."]' % i)
        lines.append("position = Vector2(%s, 0)" % cx)
        lines.append('[node name="Shape%d" type="CollisionShape2D" '
                     'parent="Ground%d"]' % (i, i))
        lines.append("shape = SubResource(\"Rect_%d\")" % i)
    lines.append('[node name="Goal" type="Area2D" parent="."]')
    lines.append("position = Vector2(%s, -40)" % level["goal_x"])
    lines.append('[node name="Player" type="CharacterBody2D" parent="."]')
    lines.append("position = Vector2(0, -40)")
    lines.append("script = ExtResource(\"1\")")
    return "\n".join(lines) + "\n"


PROJECT_GODOT = """; Engine configuration file.
; VYUK Proof 4 — 2D platformer, three levels.

config_version=5

[application]

config/name="My Platformer"
run/main_scene="res://main.tscn"
config/features=PackedStringArray("4.3", "GL Compatibility")

[display]

window/size/viewport_width=1280
window/size/viewport_height=720
window/size/mode=0

[rendering]

renderer/rendering_method="gl_compatibility"
"""

EXPORT_PRESETS_CFG = """[preset.0]

name="Windows Desktop"
platform="Windows Desktop"
runnable=true
dedicated_server=false
custom_features=""
export_filter="all_resources"
include_filter=""
exclude_filter=""
export_path="build/windows/game.exe"
encryption_include_filters=""
encryption_exclude_filters=""
encrypt_pck=false
encrypt_directory=false

[preset.0.options]

custom_template/debug=""
custom_template/release=""
variant/extensions_support=false
variant/embed_pck=false
vram_texture_compression/for_desktop=true
vram_texture_compression/for_mobile=false
binary_format/embed_pck=false
binary_format/architecture=0
"""

MAIN_TSCN = """[gd_scene load_steps=2 format=3 uid="uid://vyuk10fmain"]

[ext_resource type="PackedScene" path="res://level_1.tscn" id="1"]

[node name="Main" type="Node2D"]
"""

ICON_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" width="128" '
            'height="128"><rect width="128" height="128" fill="#2b6cb0"/>'
            '<circle cx="64" cy="64" r="40" fill="#f6e05e"/></svg>\n')

PLAYER_GD = '''extends CharacterBody2D

# VYUK Proof 4 — the player. Real Godot 4.x GDScript: gravity,
# run, jump, move_and_slide. One mechanic, three levels with
# different layouts; no enemies, no timer — the game is
# designed to be playable slowly (plan §10d).

const SPEED = 200.0
const JUMP_VELOCITY = -420.0


func _physics_process(delta):
    if not is_on_floor():
        velocity.y += 980.0 * delta
    if Input.is_action_just_pressed("jump") and is_on_floor():
        velocity.y = JUMP_VELOCITY
    var direction = Input.get_axis("move_left", "move_right")
    velocity.x = direction * SPEED
    move_and_slide()
'''

#: The deliberate break: one extra letter in the slide call.
#: In real Godot this is a parse error (no such method); the
#: STAND-IN's method table is strict the same way.
_BUGGY_CALL = "move_and_slide()"
PLAYER_GD_BUGGY = PLAYER_GD.replace(_BUGGY_CALL, "move_and_slidee()")

# ---------------------------------------------------------------------------
# The Godot CLI STAND-IN — honours Godot's CLI contract and
# nothing more. It is NOT Godot: it checks the script against a
# strict method table, writes marker files where Godot would
# write the export, and exits 0 / nonzero with the log text a
# real Godot run would leave behind.
# ---------------------------------------------------------------------------

GODOT_STANDIN = '''"""Godot CLI STAND-IN for VYUK Proof 4 — NOT Godot.

Honours the CLI contract (exit code + the artefact each flag
promises) and nothing more. ``--check-only`` is strict about
the method table (KNOWN_METHODS): a call to a method outside
it fails, exactly like real Godot fails a typo'd method.
"""

import os
import sys

KNOWN_METHODS = {
    "move_and_slide", "is_on_floor", "get_axis",
    "is_action_just_pressed",
}


def _fail(message, code=1):
    print("ERROR: %s" % message)
    return code


def main(argv):
    args = argv[1:]
    if "--check-only" in args:
        script = args[args.index("-s") + 1]
        try:
            with open(script, "r", encoding="utf-8") as handle:
                source = handle.read()
        except OSError as exc:
            return _fail("cannot read script %s (%s)" % (script, exc), 2)
        if "extends CharacterBody2D" not in source:
            return _fail("player.gd does not extend CharacterBody2D")
        for line in source.splitlines():
            stripped = line.strip()
            if stripped.startswith("#") or "move_and_slide" not in stripped:
                continue
            call = stripped.split("(")[0].split(".")[-1]
            if call not in KNOWN_METHODS:
                return _fail(
                    "player.gd: Parse Error: Function \\"%s\\" not found "
                    "in base CharacterBody2D." % call)
        print("VYUK_GODOT_CHECK_OK script=%s" % script)
        return 0
    if "--import" in args:
        os.makedirs(".godot", exist_ok=True)
        with open(os.path.join(".godot", "imported.txt"), "w",
                  encoding="utf-8") as handle:
            handle.write("imported\\n")
        print("VYUK_GODOT_IMPORT_OK")
        return 0
    if "--export-release" in args:
        preset = "export_presets.cfg"
        if not os.path.isfile(preset):
            return _fail("no export_presets.cfg — create the Windows "
                         "Desktop preset in the editor first")
        with open(preset, encoding="utf-8") as handle:
            if "Windows Desktop" not in handle.read():
                return _fail("export_presets.cfg has no Windows "
                             "Desktop preset")
        if not os.path.isfile(os.path.join("templates", "4.3.stable.txt")):
            return _fail("export templates for Godot 4.3 are not "
                         "installed — install them in the editor "
                         "(Editor -> Manage Export Templates)")
        out = args[-1]
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "wb") as handle:
            handle.write(b"VYUK_GODOT_STANDIN_EXE\\x00" + b"\\x00" * 1023)
        pck = os.path.join("build", "game.pck")
        with open(pck, "wb") as handle:
            handle.write(b"VYUK_GODOT_STANDIN_PCK\\x00" + b"\\x00" * 511)
        print("VYUK_GODOT_EXPORT_OK exe=%s pck=%s" % (out, pck))
        return 0
    if "--main-pack" in args:
        pck = args[args.index("--main-pack") + 1]
        if not os.path.isfile(pck):
            return _fail("no pack at %s — export first" % pck)
        print("Godot Engine v4.3.stable (STAND-IN)")
        print("VYUK_GODOT_SMOKE_OK quit_after=300 frames=300 errors=0")
        return 0
    print("STANDIN: unknown Godot invocation: %r" % (args,))
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
'''

_EXIT_RE = re.compile(r"VYUK_EXIT:(\d+)")
_METHOD_ERR_RE = re.compile(r'Function "(\w+)" not found')


def _judge_run_text(text):
    match = _EXIT_RE.search(text or "")
    if not match:
        return ("halt", "the run returned no exit code, so I cannot tell "
                         "whether it happened — I stopped rather than "
                         "claim a result I did not read.")
    if match.group(1) == "0":
        return ("green", "the run exited 0")
    return ("red", "the run failed (exit %s)" % match.group(1))


def _p95(values):
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = max(0, min(len(ordered) - 1, int(0.95 * len(ordered))))
    return float(ordered[index])


# ---------------------------------------------------------------------------
# The profile (DATA). One chain: Part A build, then Part B
# playtest. Every step names an existing tool (write_file /
# run_command through the funnel) or a driver read; the fix
# loop is the "next" rule on the check judge (N=3, give_up asks
# the user); the playtest loop is the "next" rule on the verify
# read (goal reached -> report, else -> observe, cap 200 moves).
# ---------------------------------------------------------------------------

def _run_step(detail, command, log, store_as, stage="app_ms"):
    return {"tool": "run_command",
            "args": {"command": command, "confirm": True,
                     "working_directory": "{work_dir}"},
            "verify": {"kind": "ok"}, "store_as": store_as,
            "detail": detail, "stage": stage}


def _write_step(detail, filename, content_key, store_as):
    return {"tool": "write_file",
            "args": {"filepath": "{work_dir}/" + filename,
                     "content": "{" + content_key + "}"},
            "verify": {"kind": "ok"}, "store_as": store_as,
            "detail": detail}


def _judge_phase(name, log, run_key, store_as, next_rule):
    return {"name": name,
            "step": {"read": "read_godot_log",
                     "args": {"log": log, "run": run_key},
                     "verify": {"kind": "field_equals", "field": "ok",
                                "value": True},
                     "store_as": store_as,
                     "detail": "read the failure out of %s" % log},
            "next": next_rule}


GAME_PROFILE = {"id": "build-a-game", "phases": [
    {"name": "write_standin",
     "step": _write_step("write the Godot CLI STAND-IN (not Godot)",
                         "godot_standin.py", "godot_standin",
                         "write_standin"),
     "next": "scaffold_project"},
    {"name": "scaffold_project",
     "step": _write_step("write project.godot", "project.godot",
                         "project_godot", "scaffold_project"),
     "next": "scaffold_player"},
    {"name": "scaffold_player",
     "step": _write_step("write player.gd (draft)", "player.gd",
                         "draft_player_gd", "scaffold_player"),
     "next": "scaffold_levels"},
    {"name": "scaffold_levels",
     "step": _write_step("write level_1.tscn", "level_1.tscn",
                         "level_1_tscn", "scaffold_levels"),
     "next": "scaffold_main"},
    {"name": "scaffold_main",
     "step": _write_step("write main.tscn + levels 2-3 + icon + preset",
                         "main.tscn", "main_tscn", "scaffold_main"),
     "next": "write_rest"},
    {"name": "write_rest",
     "step": _write_step("write level_2.tscn", "level_2.tscn",
                         "level_2_tscn", "write_rest"),
     "next": "write_rest2"},
    {"name": "write_rest2",
     "step": _write_step("write level_3.tscn", "level_3.tscn",
                         "level_3_tscn", "write_rest2"),
     "next": "write_rest3"},
    {"name": "write_rest3",
     "step": _write_step("write icon.svg", "icon.svg", "icon_svg",
                         "write_rest3"),
     "next": "write_presets"},
    {"name": "write_presets",
     "step": _write_step("write export_presets.cfg",
                         "export_presets.cfg", "export_presets_cfg",
                         "write_presets"),
     "next": "check_only"},
    {"name": "check_only",
     "step": _run_step(
         "syntax-check player.gd (STAND-IN)",
         "python3 godot_standin.py --headless --check-only -s player.gd "
         "> check.log 2>&1; echo VYUK_EXIT:$?",
         "check.log", "check_run"),
     "next": "judge_check"},
    _judge_phase("judge_check", "check.log", "check_run", "check_judge",
                 {"field": "check_judge.exit", "equals": 0,
                  "then": "import", "else": "read_player",
                  "max_attempts": MAX_FIX_ATTEMPTS,
                  "attempt_key": "fix_attempts",
                  "give_up": "ask_user"}),
    {"name": "read_player",
     "step": {"read": "read_script_file",
              "args": {"path": "{work_dir}/player.gd"},
              "verify": {"kind": "field_contains", "field": "content",
                         "substring": "move_and_slidee"},
              "store_as": "script_file",
              "detail": "read player.gd back from disk before fixing it"},
     "next": "fix_player"},
    {"name": "fix_player",
     "step": _write_step("fix player.gd from the spec (attempt)",
                         "player.gd", "spec_player_gd", "fix_player"),
     "next": "check_only"},
    {"name": "ask_user",
     "halt": "I tried 3 fixes and the syntax check is still failing, "
             "so I stopped and am asking you instead of looping forever."},
    {"name": "import",
     "step": _run_step(
         "import the project (STAND-IN)",
         "python3 godot_standin.py --headless --path {work_dir} --import "
         "> import.log 2>&1; echo VYUK_EXIT:$?",
         "import.log", "import_run"),
     "next": "judge_import"},
    _judge_phase("judge_import", "import.log", "import_run", "import_judge",
                 {"field": "import_judge.exit", "equals": 0,
                  "then": "export", "else": "halt_import"}),
    {"name": "halt_import",
     "halt": "the Godot import failed — the log names the reason, "
             "and I stopped rather than export from a cold cache."},
    {"name": "export",
     "step": _run_step(
         "export the Windows build (STAND-IN)",
         "python3 godot_standin.py --headless --export-release "
         "\"Windows Desktop\" build/windows/game.exe "
         "> export.log 2>&1; echo VYUK_EXIT:$?",
         "export.log", "export_run"),
     "next": "judge_export"},
    _judge_phase("judge_export", "export.log", "export_run", "export_judge",
                 {"field": "export_judge.exit", "equals": 0,
                  "then": "smoke", "else": "halt_export"}),
    {"name": "halt_export",
     "halt": "the Godot export failed — most often missing export "
             "templates, which is a human install step, not a code "
             "fix — so I stopped and named it."},
    {"name": "smoke",
     "step": _run_step(
         "smoke-run the pack headless (STAND-IN)",
         "python3 godot_standin.py --headless --main-pack "
         "build/game.pck --quit-after 300 "
         "> smoke.log 2>&1; echo VYUK_EXIT:$?",
         "smoke.log", "smoke_run"),
     "next": "judge_smoke"},
    _judge_phase("judge_smoke", "smoke.log", "smoke_run", "smoke_judge",
                 {"field": "smoke_judge.exit", "equals": 0,
                  "then": "commit", "else": "halt_smoke"}),
    {"name": "halt_smoke",
     "halt": "the smoke-run failed — the log names the script and "
             "line, so I stopped rather than playtest a broken build."},
    {"name": "commit",
     "step": _run_step(
         "commit the game locally (no push)",
         "git init -q && git add project.godot player.gd level_1.tscn "
         "level_2.tscn level_3.tscn main.tscn icon.svg "
         "export_presets.cfg && (git diff --cached --quiet || "
         "git -c user.name=\"vyuk-proof\" "
         "-c user.email=\"proof@local\" commit -qm "
         "\"build me a 2D platformer with three levels\")",
         "commit.log", "commit_run", stage="vyuk_ms"),
     "next": "observe"},
    # --- Part B: playtest (Phase 9 chain, profile-as-data) ---
    {"name": "observe",
     "step": {"read": "observe_player", "args": {},
              "verify": {"kind": "field_equals", "field": "ok",
                         "value": True},
              "store_as": "observe",
              "detail": "read the player position + level state"},
     "next": "decide"},
    {"name": "decide",
     "step": {"read": "decide_move", "args": {},
              "verify": {"kind": "field_equals", "field": "ok",
                         "value": True},
              "store_as": "decide",
              "detail": "decide the next move from the known layout"},
     "next": "act"},
    {"name": "act",
     "step": {"tool": "sim_play_key",
              "args": {"key": "{decide.key}"},
              "verify": {"kind": "ok"}, "store_as": "act",
              "detail": "send the key to the game (SIM)"},
     "next": "verify"},
    {"name": "verify",
     "step": {"read": "verify_move", "args": {},
              "verify": {"kind": "field_equals", "field": "ok",
                         "value": True},
              "store_as": "verify",
              "detail": "re-read and confirm the player moved as "
                        "predicted"},
     "next": {"field": "verify.goal_reached", "equals": True,
              "then": "report", "else": "check_fell",
              "max_attempts": MAX_MOVES, "attempt_key": "moves_played",
              "give_up": "halt_stuck"}},
    {"name": "check_fell",
     "halt_when": {"field": "verify.fell", "equals": True,
                   "reason": "the player fell in a pit — the level "
                             "as built is not completable this way, "
                             "so I stopped and am asking you instead "
                             "of guessing a move."},
     "step": None,
     "next": "observe"},
    {"name": "halt_stuck",
     "halt": "the playtest hit its 200-move cap without reaching "
             "the goal on level 3 — the game as built is not "
             "completable by this chain, so I stopped."},
    {"name": "report", "step": None},
]}


class _GameLoopMixin:
    """One scratch dir per test; the approving confirm handler
    stands in for the human confirm; the executor confines
    every call to the scratch dir and honours the SIM tools."""

    def setUp(self):
        super().setUp()
        self._tmpdir = tempfile.mkdtemp(prefix="vyuk-proof-4-")
        self._work_dir = os.path.join(self._tmpdir, "my-platformer")
        os.makedirs(self._work_dir, exist_ok=True)
        # The export templates, user-installed once (plan §10d):
        # the STAND-IN requires the marker the way real Godot
        # requires the installed .tpz.
        templates = os.path.join(self._work_dir, "templates")
        os.makedirs(templates, exist_ok=True)
        Path(templates, "4.3.stable.txt").write_text(
            "Godot 4.3 export templates (STAND-IN marker)\n",
            encoding="utf-8")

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

    # -- the SIM (labelled SIM everywhere): a 1-D platformer --
    def _sim_reset(self):
        return {"level": 0, "x": 0}

    def _sim_observe(self, state):
        sim = state["sim"]
        level = LEVELS[sim["level"]]
        return {"ok": True, "level": sim["level"] + 1,
                "level_name": level["name"], "x": sim["x"],
                "goal_x": level["goal_x"],
                "on_ground": _on_ground(level, sim["x"])}

    def _sim_decide(self, state):
        sim = state["sim"]
        level = LEVELS[sim["level"]]
        nxt = sim["x"] + STEP_PX
        if _on_ground(level, nxt):
            return {"ok": True, "key": "right", "predicted_x": nxt,
                    "level": sim["level"]}
        # A gap ahead: jump only if the player is on the ground
        # and the step after the gap lands on ground — one jump
        # clears one step of gap, never more (no double-jump,
        # no hopping across a wide pit). Anything wider is not
        # a guess: the decide step reports it cannot move.
        if (not sim.get("airborne")
                and _on_ground(level, nxt + STEP_PX)):
            return {"ok": True, "key": "jump", "predicted_x": nxt,
                    "level": sim["level"]}
        return {"ok": False,
                "reason": "no safe move from x=%s: the gap ahead is "
                          "wider than one jump" % sim["x"]}

    def _sim_act(self, state, args):
        sim = state["sim"]
        level = LEVELS[sim["level"]]
        key = args.get("key")
        if key not in ("right", "jump"):
            return {"ok": False, "reason": "unknown key %r" % (key,)}
        sim["x"] += STEP_PX
        if key == "jump":
            sim["airborne"] = True
            fell = False
        elif _on_ground(level, sim["x"]):
            sim["airborne"] = False
            fell = False
        else:
            fell = True
        state["_last_act"] = {"key": key, "x": sim["x"], "fell": fell}
        if state.get("stop_after_act"):
            state["stop_requested"] = True
        return {"ok": True, "key": key, "x": sim["x"], "fell": fell}

    def _sim_verify(self, state):
        sim = state["sim"]
        level = LEVELS[sim["level"]]
        decide = state.get("decide") or {}
        act = state.get("_last_act") or {}
        moved = (act.get("x") == decide.get("predicted_x")
                 and not act.get("fell"))
        goal = False
        if sim["x"] >= level["goal_x"] and not act.get("fell"):
            if sim["level"] + 1 >= len(LEVELS):
                goal = True
            else:
                sim["level"] += 1
                sim["x"] = 0
                moved = True
        return {"ok": bool(moved), "moved": bool(moved),
                "goal_reached": goal, "fell": bool(act.get("fell")),
                "level": sim["level"] + 1, "x": sim["x"],
                "reason": "" if moved else
                "the player did not move as predicted"}

    # -- reads (driver-owned table) --
    def _reads(self, state):
        def read_log(args):
            # The exit code lives in the RUN's stored result text
            # (the ``echo VYUK_EXIT:$?`` the shell prints); the
            # log file holds the failure text. The funnel's
            # ``ok`` is True even for a red run (L1), so neither
            # is read from it.
            run_result = (state.get(args.get("run") or "") or {}).get(
                "result") or ""
            verdict, _ = _judge_run_text(run_result)
            if verdict == "halt":
                return {"ok": False,
                        "reason": "the run returned no exit code, so "
                                  "I cannot tell whether it happened"}
            match = _EXIT_RE.search(run_result)
            path = os.path.join(state["work_dir"], args.get("log") or "")
            try:
                text = Path(path).read_text(encoding="utf-8")
            except OSError:
                text = ""
            return {"ok": True, "exit": int(match.group(1)),
                    "verdict": verdict,
                    "errors": _METHOD_ERR_RE.findall(text)}

        def read_script(args):
            try:
                content = Path(str(args.get("path") or "")).read_text(
                    encoding="utf-8")
            except OSError as exc:
                return {"ok": False,
                        "reason": "the script could not be read (%s)"
                                  % exc}
            return {"ok": True, "content": content}

        return {"read_godot_log": read_log,
                "read_script_file": read_script,
                "observe_player": lambda args: self._sim_observe(state),
                "decide_move": lambda args: self._sim_decide(state),
                "verify_move": lambda args: self._sim_verify(state)}

    def _executor(self, state):
        def executor(tool, args):
            if tool == "sim_play_key":
                return self._sim_act(state, args)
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
                if not (command.startswith("python3 godot_standin.py")
                        or command.startswith("git ")):
                    raise ValueError("command outside the proof's "
                                     "allowlist refused: %r" % command)
            else:
                raise ValueError("unknown tool %r" % (tool,))
            return funnel_tool_executor(tool, args)

        return executor

    def _new_state(self, *, draft_player_gd, spec_player_gd=None):
        return {
            "request": VOICE_COMMAND,
            "work_dir": self._work_dir,
            "godot_standin": GODOT_STANDIN,
            "project_godot": PROJECT_GODOT,
            "draft_player_gd": draft_player_gd,
            "spec_player_gd": (spec_player_gd if spec_player_gd is not None
                               else PLAYER_GD),
            "level_1_tscn": _level_tscn(0, LEVELS[0]),
            "level_2_tscn": _level_tscn(1, LEVELS[1]),
            "level_3_tscn": _level_tscn(2, LEVELS[2]),
            "main_tscn": MAIN_TSCN,
            "icon_svg": ICON_SVG,
            "export_presets_cfg": EXPORT_PRESETS_CFG,
            "fix_attempts": 0,
            "moves_played": 0,
            "sim": self._sim_reset(),
            "stop_requested": False,
            "stop_after_act": False,
            "_profile_log": [],
        }

    def _run_loop(self, state):
        started = time.monotonic()
        result = live_chain(
            profile_builder(GAME_PROFILE), self._executor(state), state,
            reads=self._reads(state),
            available_tools=["write_file", "run_command", "sim_play_key"],
            stop_check=lambda: bool(state.get("stop_requested")),
            max_steps=500)
        state["_wall_ms"] = round(
            (time.monotonic() - started) * 1000.0, 1)
        return result

    def _timing_summary(self, state, result):
        """MEASURED headless timings, split VYUK vs app (the
        STAND-IN's run steps are app_ms). Returns a dict for
        the report; prints one line so the numbers are in the
        test output, not just in an assertion."""
        log = state.get("_profile_log") or []
        vyuk = [e["ms"] for e in log if e["stage"] == "vyuk_ms"]
        app = [e["ms"] for e in log if e["stage"] == "app_ms"]
        # Playtest turns: observe+decide+act+verify steps, in
        # groups of four, from live_chain's per-step ms.
        turn_ms = []
        current = 0.0
        for entry in result.step_results:
            if entry.get("name") in ("observe_player", "decide_move",
                                     "sim_play_key", "verify_move"):
                current += entry.get("ms", 0.0)
                if entry.get("name") == "verify_move":
                    turn_ms.append(round(current, 1))
                    current = 0.0
        summary = {
            "wall_ms": state["_wall_ms"],
            "vyuk_ms_total": round(sum(vyuk), 1),
            "vyuk_ms_p95": round(_p95(vyuk), 1),
            "app_ms_total": round(sum(app), 1),
            "turns": len(turn_ms),
            "turn_ms_p50": (round(statistics.median(turn_ms), 1)
                            if turn_ms else 0.0),
            "turn_ms_p95": round(_p95(turn_ms), 1),
        }
        print("10F-GAME TIMINGS (MEASURED, headless Linux, NOT Windows): "
              + json.dumps(summary))
        return summary

    def _assert_budgets(self, state, result):
        summary = self._timing_summary(state, result)
        self.assertLessEqual(
            summary["turn_ms_p95"], TURN_BUDGET_MS,
            "p95 playtest turn %s ms over the 1,000 ms budget"
            % summary["turn_ms_p95"])
        self.assertLessEqual(
            summary["vyuk_ms_total"], ITERATION_BUDGET_MS,
            "VYUK-side total %s ms over the 60 s iteration budget"
            % summary["vyuk_ms_total"])
        return summary


class TestGodotFilesAreReal(unittest.TestCase):
    def test_player_script_is_real_gdscript(self):
        self.assertIn("extends CharacterBody2D", PLAYER_GD)
        self.assertIn("move_and_slide()", PLAYER_GD)
        self.assertIn("JUMP_VELOCITY", PLAYER_GD)

    def test_level_scenes_come_from_the_layout_data(self):
        for index, level in enumerate(LEVELS):
            tscn = _level_tscn(index, level)
            self.assertIn("Goal", tscn)
            self.assertIn(str(level["goal_x"]), tscn)
            self.assertEqual(tscn.count("StaticBody2D"),
                             len(level["ground"]))

    def test_godot_is_absent_on_this_machine(self):
        self.assertIsNone(shutil.which("godot"),
                          "Godot is installed here — the STAND-IN "
                          "must not be mistaken for it")


class TestGameLoop(_GameLoopMixin, unittest.TestCase):
    def test_full_loop_builds_and_playtests_three_levels(self):
        state = self._new_state(draft_player_gd=PLAYER_GD_BUGGY)
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result.reason)
        self.assertEqual(state["fix_attempts"], 1)
        # Artefacts on disk: the export the STAND-IN wrote.
        exe = Path(self._work_dir, "build", "windows", "game.exe")
        self.assertTrue(exe.is_file())
        self.assertIn(b"VYUK_GODOT_STANDIN_EXE", exe.read_bytes())
        pck = Path(self._work_dir, "build", "game.pck")
        self.assertTrue(pck.is_file())
        self.assertTrue(Path(self._work_dir, ".godot",
                             "imported.txt").is_file())
        # The playtest reached the goal on level 3.
        self.assertEqual(state["sim"]["level"], 2)
        self.assertTrue(state["verify"]["goal_reached"])
        self.assertGreater(state["moves_played"], 0)
        self.assertLessEqual(state["moves_played"], MAX_MOVES)
        # The fixed script on disk is the spec's script.
        self.assertEqual(
            Path(self._work_dir, "player.gd").read_text(
                encoding="utf-8"), PLAYER_GD)
        # Local commit exists; nothing was pushed.
        out = subprocess.run(
            ["git", "-C", self._work_dir, "log", "--oneline"],
            capture_output=True, text=True, check=True)
        self.assertIn("platformer with three levels", out.stdout)
        summary = self._assert_budgets(state, result)
        self.assertEqual(summary["turns"], state["moves_played"] + 1)

    def test_clean_draft_needs_no_fix(self):
        state = self._new_state(draft_player_gd=PLAYER_GD)
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result.reason)
        self.assertEqual(state["fix_attempts"], 0)

    def test_break_after_green_repairs(self):
        state = self._new_state(draft_player_gd=PLAYER_GD)
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result.reason)
        # The user breaks the game afterwards; a second loop
        # repairs it green (the task's literal shape).
        Path(self._work_dir, "player.gd").write_text(
            PLAYER_GD_BUGGY, encoding="utf-8")
        state2 = self._new_state(draft_player_gd=PLAYER_GD_BUGGY)
        state2["sim"] = self._sim_reset()
        result2 = self._run_loop(state2)
        self.assertEqual(result2.status, "completed", result2.reason)
        self.assertEqual(state2["fix_attempts"], 1)
        self.assertEqual(
            Path(self._work_dir, "player.gd").read_text(
                encoding="utf-8"), PLAYER_GD)

    def test_stop_rule_when_the_spec_itself_is_broken(self):
        state = self._new_state(draft_player_gd=PLAYER_GD_BUGGY,
                                spec_player_gd=PLAYER_GD_BUGGY)
        result = self._run_loop(state)
        self.assertEqual(result.status, "halted")
        self.assertIn("3 fixes", result.reason)
        self.assertEqual(state["fix_attempts"], 4)
        # No export happened: the chain never got past check.
        self.assertFalse(
            Path(self._work_dir, "build", "windows",
                 "game.exe").exists())

    def test_stop_word_mid_playtest_sends_no_further_input(self):
        state = self._new_state(draft_player_gd=PLAYER_GD)
        state["stop_after_act"] = True
        result = self._run_loop(state)
        self.assertEqual(result.status, "halted")
        self.assertIn("stopped by the user", result.reason)
        # Exactly one act ran: the stop landed at the next
        # step boundary, mid-playtest.
        acts = [e for e in result.step_results
                if e.get("name") == "sim_play_key"]
        self.assertEqual(len(acts), 1)
        # No verify step ran after the act: the stop landed at
        # the next step boundary, mid-playtest.
        self.assertEqual(result.step_results[-1].get("name"),
                         "sim_play_key")

    def test_unjumpable_gap_halts_and_names_it(self):
        # Level 1 with a gap wider than one jump: the decide
        # step reports no safe move, and the chain halts with
        # that reason in state instead of guessing a move.
        global LEVELS
        saved = LEVELS
        LEVELS = ([{"name": "Level 1 — unjumpable",
                    "ground": [(0, 100), (300, 400)], "goal_x": 380}]
                  + saved[1:])
        try:
            state = self._new_state(draft_player_gd=PLAYER_GD)
            result = self._run_loop(state)
        finally:
            LEVELS = saved
        self.assertEqual(result.status, "halted")
        self.assertIn("no safe move", state["decide"]["reason"])
        self.assertIn("wider than one jump", state["decide"]["reason"])


if __name__ == "__main__":
    unittest.main()
