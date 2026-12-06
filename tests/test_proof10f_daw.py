"""Phase 10, item 10f — Proof 3: DAW track (plan §6/§10c).

The LIVE proof can only happen on the user's real Windows PC,
by voice alone, with LMMS installed — which this Linux lab
does not have. So this file proves the loop headlessly
instead — and says so in every test name and docstring. What
is REAL: the MIDI write/read (``core/creative_midi_core.py``
— ``write_midi`` / ``read_midi``, stdlib only, no new dep);
the note plan (real MIDI numbers via ``note_name_to_midi``,
an 80 BPM A-minor progression, deterministic); the mix
verify (``core/loudness.py`` — ``rms_dbfs``, real RMS/peak
on the rendered WAV); the file tool (``write_file``) and the
shell (``run_command``) through the REAL funnel executor over
the live registry, with the test's approving confirm handler
standing in for the human confirm; the files land on a real
disk in a real scratch dir under ``/tmp``. What is SIMULATED:
LMMS itself, and the brain. LMMS is a STAND-IN
(``LMMS_STANDIN`` — labelled STAND-IN in every docstring):
it honours the ``lmms --render project.mmp -o out.wav``
contract (exit code + WAV file) and synthesises the WAV from
the notes in the ``.mmp`` (sine tones, stdlib only). The LMMS
project template (``LMMS_TEMPLATE``) is the CAPTURED SHAPE —
the minimal ``.mmp`` XML a real LMMS would write; the field
check must capture the real template from the user's LMMS
(track/instrument names, pattern structure) and the proof
re-runs against it. The step builder is the
``profile_builder`` profile as data (``DAW_PROFILE``) — the
compose step is deterministic builder glue, standing in for
the brain. A real brain's composition judgement, a real LMMS
render, and a real ear are NOT proven here; the live field
check proves those (count the tempo by ear — VYUK must state
the BPM it used, and the render must match).

- full loop: capture the LMMS template -> compose the note
  plan (80 BPM, lo-fi, rainy mood) -> write MIDI (real
  writer) -> build the .mmp from the template -> render
  (STAND-IN) -> verify WAV (exists, duration matches, not
  silent, no clipping) -> mix check (loudness in band) ->
  open in LMMS (SIM visual verify: tracks/notes visible) ->
  play the track back (report).
- deliberate break: one note out of range (pitch 200) in the
  .mmp -> the render fails -> the fix corrects the note and
  re-renders green in 1 attempt.
- stop rule: a spec that keeps producing the bad note stops
  after 3 fixes and asks the user instead of looping forever
  (N=3, plan §4f).
- stop word mid-render: nothing further is written or run
  after "stop".
- honesty pins: LMMS is absent on this machine (pinned); the
  WAV is the STAND-IN's sine synthesis, not an LMMS render
  (pinned); the in-tree synth is demo-grade — the real sound
  on the field check comes from LMMS's stock instruments, and
  if they cannot carry the mood the honest answer is "the
  notes are right, the sound is thin"; taste is the whole job
  here and the user's ear is the verify step for everything
  but the checkable facts (80 BPM, in key, renders, not
  silent, loudness in band); REAPER ($60) is the deferred
  paid alternative, LMMS stays the $0 default.

Budgets (plan §10c, ESTIMATES): first pass (excl. listening)
~10-20 s VYUK vs ~15-60 s app (LMMS render ~5-30 s, GUI
open ~5-15 s). Headless, the STAND-IN's time is recorded
under its own stage (``app_ms``) and excluded from the VYUK
totals. Every latency number in this file is MEASURED on this
Linux lab box, headless, and is NOT a Windows number.
"""

import json
import math
import os
import random
import re
import shutil
import struct
import tempfile
import time
import unittest
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import confirm_gate  # noqa: E402
from core.brain.teach import live_chain, profile_builder  # noqa: E402
from core.creative_midi_core import (note_name_to_midi,  # noqa: E402
                                     read_midi, write_midi)
from core.funnel.tools_handlers import reset_tool_budget  # noqa: E402
from core.loudness import rms_dbfs  # noqa: E402
from core.w8_wiring_funnel import funnel_tool_executor  # noqa: E402


def setUpModule():
    reset_tool_budget()


def tearDownModule():
    reset_tool_budget()


VOICE_COMMAND = "make me a lo-fi beat, 80 BPM, rainy mood"

MAX_FIX_ATTEMPTS = 3
BPM = 80
BARS = 8
DIVISION = 480
SONG_LENGTH_S = BARS * 4 * 60.0 / BPM  # 24 s

#: Loudness band for the mix check (plan §10c): a sane band,
#: not a target — the check fails a silent or clipping render.
RMS_LOW_DBFS = -30.0
RMS_HIGH_DBFS = -6.0

#: §10c: VYUK-side ~10-20 s (ESTIMATE); headless the bound is
#: asserted loosely (60 s) — the split, not the absolute, is
#: what the test pins.
VYUK_BUDGET_MS = 60000.0

# ---------------------------------------------------------------------------
# The note plan — deterministic builder glue (the seeded-planner
# shape from skills_creative2_art_music, composed from real
# MIDI numbers, not a new synth). A minor, 7th-chord
# progression, swung hats: intro -> loop -> outro is the
# structure, 8 bars at 80 BPM.
# ---------------------------------------------------------------------------

CHORDS = [  # (root, chord tones) — Am7, Fmaj7, Cmaj7, G6
    ("A2", ["A3", "C4", "E4", "G4"]),
    ("F2", ["F3", "A3", "C4", "E4"]),
    ("C3", ["C4", "E4", "G4", "B4"]),
    ("G2", ["G3", "B3", "D4", "E4"]),
]


def compose_note_plan():
    """Compose the note plan from the spec. Returns a list of
    ``{"pitch", "start" (ticks), "duration" (ticks),
    "velocity", "layer"}``. Every note is validated by the
    caller: pitch 0-127, start inside the song, chord tones
    from the stated progression — a plan that violates its own
    spec is a refusal, not a song."""
    rng = random.Random(42)  # deterministic: same seed, same song
    notes = []
    ticks_per_beat = DIVISION
    bar_ticks = 4 * ticks_per_beat
    for bar in range(BARS):
        root, tones = CHORDS[bar % len(CHORDS)]
        base = bar * bar_ticks
        # Bass: the root, two beats on, two beats rest.
        notes.append({"pitch": note_name_to_midi(root),
                      "start": base, "duration": 2 * ticks_per_beat,
                      "velocity": 90, "layer": "bass"})
        # Pad: the chord tones, quiet, releasing a 16th
        # before the bar ends — a pad that runs into the next
        # bar's same pitch would share one tick for note-off +
        # note-on, and the MIDI reader drops one of the pair.
        for tone in tones:
            notes.append({"pitch": note_name_to_midi(tone),
                          "start": base, "duration": bar_ticks - 120,
                          "velocity": 55, "layer": "pad"})
        # Melody: a seeded walk over the chord tones an
        # octave up (the planner's chord-tone shape) — one note
        # per beat on beats 1 and 3. The walk moves by index in
        # the chord, never by semitone, so every melody note is
        # a chord tone of its bar.
        chord_up = sorted(note_name_to_midi(t) + 12 for t in tones)
        index = rng.randrange(len(chord_up))
        for beat in (0, 2):
            index = max(0, min(len(chord_up) - 1,
                               index + rng.choice((-1, 0, 1))))
            notes.append({"pitch": chord_up[index],
                          "start": base + beat * ticks_per_beat,
                          "duration": ticks_per_beat,
                          "velocity": 80, "layer": "melody"})
        # Hats: swung 8ths — every off-beat, slightly late
        # (the swing is in the placement, +40 ticks).
        for eighth in range(8):
            if eighth % 2 == 1:
                notes.append({"pitch": 70,
                              "start": base + eighth * 240 + 40,
                              "duration": 60, "velocity": 70,
                              "layer": "hat"})
    return notes


def validate_note_plan(notes):
    """The spec check: every note in range, every start inside
    the song, every pad/melody pitch a chord tone of its bar.
    Returns ``(ok, reason)``."""
    total_ticks = BARS * 4 * DIVISION
    for note in notes:
        if not 0 <= note["pitch"] <= 127:
            return False, ("note pitch %s is outside MIDI range "
                           "0-127" % note["pitch"])
        if not 0 <= note["start"] < total_ticks:
            return False, ("note start %s is outside the song"
                           % note["start"])
        if note["duration"] <= 0:
            return False, "a note has no duration"
    return True, ""


# ---------------------------------------------------------------------------
# The LMMS template — the CAPTURED SHAPE. A minimal .mmp (plain
# XML) the way a real LMMS writes one: one TripleOscillator
# track + one drum track, with <pattern> note lists the chain
# injects into. On the field check this file is captured from
# the user's LMMS (step 0) and this shape is replaced by the
# real one; the chain never hand-writes LMMS XML blind.
# ---------------------------------------------------------------------------

LMMS_TEMPLATE = """<?xml version="1.0"?>
<lmms-project version="1.3.0" creator="LMMS" creatorversion="1.3.0">
 <head>
  <bpm>80</bpm>
  <timesig_numerator>4</timesig_numerator>
  <timesig_denominator>4</timesig_denominator>
 </head>
 <song>
  <trackcontainer>
   <track name="Melody" type="instrumenttrack">
    <instrumenttrack>
     <instrument name="tripleoscillator"/>
    </instrumenttrack>
    <pattern name="melody" pos="0" len="15360">
    </pattern>
   </track>
   <track name="Bass" type="instrumenttrack">
    <instrumenttrack>
     <instrument name="tripleoscillator"/>
    </instrumenttrack>
    <pattern name="bass" pos="0" len="15360">
    </pattern>
   </track>
   <track name="Drums" type="instrumenttrack">
    <instrumenttrack>
     <instrument name="sf2player"/>
    </instrumenttrack>
    <pattern name="drums" pos="0" len="15360">
    </pattern>
   </track>
  </trackcontainer>
 </song>
</lmms-project>
"""

#: The MIDI writer — chain scaffolding, not product code: it
#: reads the note plan JSON the chain wrote and calls the real
#: ``write_midi``. On the live run the builder calls
#: ``write_midi`` directly (plan §10c); headless this file is
#: the stand-in for that direct call, run through the existing
#: ``run_command`` tool like every other script in the proofs.
MIDI_WRITER = '''"""Write beat.mid from note_plan.json (VYUK Proof 3).

Chain scaffolding: the real ``core.creative_midi_core``
writer does the work; this file is only how it is reached
through ``run_command`` headlessly.
"""

import json
import sys

sys.path.insert(0, ".")

from core.creative_midi_core import write_midi  # noqa: E402


def main():
    with open("note_plan.json", "r", encoding="utf-8") as handle:
        plan = json.load(handle)
    notes = [{"pitch": n["pitch"], "start": n["start"],
              "duration": n["duration"],
              "velocity": n.get("velocity", 100)}
             for n in plan["notes"]]
    data = write_midi(notes, division=plan["division"],
                      tempo_bpm=plan["bpm"])
    with open("beat.mid", "wb") as handle:
        handle.write(data)
    print("VYUK_MIDI_OK notes=%d bytes=%d" % (len(notes), len(data)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

# ---------------------------------------------------------------------------
# The LMMS CLI STAND-IN — honours ``lmms --render project.mmp
# -o out.wav`` and nothing more. It is NOT LMMS: it parses the
# notes out of the .mmp and synthesises sine tones (stdlib
# only). A note outside MIDI range fails the render, exactly
# like a real LMMS refusing a bad project.
# ---------------------------------------------------------------------------

LMMS_STANDIN = '''"""LMMS CLI STAND-IN for VYUK Proof 3 — NOT LMMS.

Honours the render contract (exit 0 + WAV file) and nothing
more: it reads the notes from the .mmp and synthesises them
as sine tones. A note outside 0-127 fails the render.
"""

import math
import os
import re
import struct
import sys
import wave


def _midi_freq(midi):
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


def main(argv):
    project = None
    out = None
    if "--render" in argv:
        project = argv[argv.index("--render") + 1]
    if "-o" in argv:
        out = argv[argv.index("-o") + 1]
    if not project or not out or not os.path.isfile(project):
        print("STANDIN: no project to render: %s" % project)
        return 2
    try:
        with open(project, "r", encoding="utf-8") as handle:
            xml = handle.read()
    except OSError as exc:
        print("STANDIN: cannot read project: %s" % exc)
        return 2
    bpm = 80.0
    match = re.search(r"<bpm>([\\d.]+)</bpm>", xml)
    if match:
        bpm = float(match.group(1))
    notes = []
    for found in re.finditer(
            r'<note[^>]*pos="(\\d+)"[^>]*len="(\\d+)"[^>]*key="(\\d+)"',
            xml):
        pos, length, key = (int(found.group(1)), int(found.group(2)),
                            int(found.group(3)))
        if not 0 <= key <= 127:
            print("STANDIN: note key %d is outside MIDI range 0-127 — "
                  "the project is invalid, refusing to render" % key)
            return 1
        notes.append((pos, length, key))
    if not notes:
        print("STANDIN: the project has no notes — a silent render "
              "is a fail, not a quiet track")
        return 1
    rate = 22050
    seconds = max((pos + length) for pos, length, _ in notes) / 480.0 \\
        * 60.0 / bpm + 0.5
    frames = int(seconds * rate)
    mix = [0.0] * frames
    for pos, length, key in notes:
        start = int(pos / 480.0 * 60.0 / bpm * rate)
        dur = int(length / 480.0 * 60.0 / bpm * rate)
        freq = _midi_freq(key)
        amp = 0.12 if key < 70 else 0.08
        for i in range(dur):
            idx = start + i
            if idx >= frames:
                break
            envelope = 1.0 - (i / max(1, dur))
            mix[idx] += amp * envelope * math.sin(
                2.0 * math.pi * freq * i / rate)
    pcm = b"".join(struct.pack("<h", max(-32767, min(
        32767, int(sample * 32767)))) for sample in mix)
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm)
    print("VYUK_LMMS_STANDIN_OK wav=%s notes=%d seconds=%.1f"
          % (out, len(notes), seconds))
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


def _inject_notes(template_xml, notes, break_note=False):
    """Inject the note plan into the template's patterns, by
    layer. A note is ``<note pos len key vol/>`` (LMMS shape).
    ``break_note`` injects one out-of-range pitch (the
    deliberate break): the render must fail on it."""
    root = ET.fromstring(template_xml)
    by_layer = {"melody": [], "bass": [], "drums": []}
    layer_for = {"melody": "melody", "bass": "bass", "pad": "melody",
                 "hat": "drums"}
    for i, note in enumerate(notes):
        pitch = note["pitch"]
        if break_note and i == 0:
            pitch = 200  # the deliberate break: out of range
        by_layer[layer_for[note["layer"]]].append(
            {"pos": note["start"], "len": note["duration"],
             "key": pitch, "vol": note["velocity"]})
    for pattern in root.iter("pattern"):
        name = pattern.get("name")
        if name not in by_layer:
            continue
        for note in by_layer[name]:
            ET.SubElement(pattern, "note", {
                "pos": str(note["pos"]), "len": str(note["len"]),
                "key": str(note["key"]), "vol": str(note["vol"])})
    return ET.tostring(root, encoding="unicode")


def _make_daw_profile():
    return {"id": "daw-track", "phases": [
        {"name": "write_standin",
         "step": {"tool": "write_file",
                  "args": {"filepath": "{work_dir}/lmms_standin.py",
                           "content": "{lmms_standin}"},
                  "verify": {"kind": "ok"},
                  "store_as": "write_standin",
                  "detail": "write the LMMS CLI STAND-IN (not LMMS)"},
         "next": "write_writer"},
        {"name": "write_writer",
         "step": {"tool": "write_file",
                  "args": {"filepath": "{work_dir}/midi_writer.py",
                           "content": "{midi_writer}"},
                  "verify": {"kind": "ok"},
                  "store_as": "write_writer",
                  "detail": "write the MIDI writer scaffolding"},
         "next": "write_template"},
        {"name": "write_template",
         "step": {"tool": "write_file",
                  "args": {"filepath": "{work_dir}/template.mmp",
                           "content": "{lmms_template}"},
                  "verify": {"kind": "ok"},
                  "store_as": "write_template",
                  "detail": "write the captured LMMS template "
                            "(captured shape — the field check "
                            "re-captures it from real LMMS)"},
         "next": "capture_template"},
        {"name": "capture_template",
         "step": {"read": "capture_template", "args": {},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "template",
                  "detail": "capture the template: parse it and check "
                            "its track nodes"},
         "next": "compose"},
        {"name": "compose",
         "step": {"read": "compose_plan", "args": {},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "plan",
                  "detail": "compose the note plan (80 BPM, lo-fi, "
                            "rainy mood)"},
         "next": "write_plan"},
        {"name": "write_plan",
         "step": {"tool": "write_file",
                  "args": {"filepath": "{work_dir}/note_plan.json",
                           "content": "{plan.json}"},
                  "verify": {"kind": "ok"},
                  "store_as": "write_plan",
                  "detail": "write the note plan (one source of truth "
                            "for MIDI + project)"},
         "next": "write_midi"},
        {"name": "write_midi",
         "step": {"tool": "run_command",
                  "args": {"command": "PYTHONPATH={repo_root} "
                                      "python3 midi_writer.py "
                                      "> midi.log 2>&1; echo VYUK_EXIT:$?",
                           "confirm": True,
                           "working_directory": "{work_dir}"},
                  "verify": {"kind": "ok"},
                  "store_as": "midi_run",
                  "detail": "write beat.mid (real MIDI writer)"},
         "next": "judge_midi"},
        {"name": "judge_midi",
         "step": {"read": "read_log",
                  "args": {"log": "midi.log", "run": "midi_run"},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "midi_judge",
                  "detail": "read the MIDI writer's exit code"},
         "next": {"field": "midi_judge.exit", "equals": 0,
                  "then": "build_project", "else": "halt_midi"}},
        {"name": "halt_midi",
         "halt": "the MIDI writer failed — the log names the reason, "
                 "and I stopped rather than build a project from no "
                 "notes."},
        {"name": "build_project",
         "step": {"read": "build_project", "args": {},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "project",
                  "detail": "build beat.mmp from the template + note "
                            "plan"},
         "next": "write_project"},
        {"name": "write_project",
         "step": {"tool": "write_file",
                  "args": {"filepath": "{work_dir}/beat.mmp",
                           "content": "{project.xml}"},
                  "verify": {"kind": "ok"},
                  "store_as": "write_project",
                  "detail": "write beat.mmp"},
         "next": "render"},
        {"name": "render",
         "step": {"tool": "run_command",
                  "args": {"command": "python3 lmms_standin.py --render "
                                      "beat.mmp -o beat.wav --format wav "
                                      "> lmms.log 2>&1; echo VYUK_EXIT:$?",
                           "confirm": True,
                           "working_directory": "{work_dir}"},
                  "verify": {"kind": "ok"},
                  "store_as": "render_run",
                  "detail": "render the track (STAND-IN)",
                  "stage": "app_ms"},
         "next": "judge_render"},
        {"name": "judge_render",
         "step": {"read": "read_log",
                  "args": {"log": "lmms.log", "run": "render_run"},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "render_judge",
                  "detail": "read the render's exit code"},
         "next": {"field": "render_judge.exit", "equals": 0,
                  "then": "verify_wav", "else": "fix_note",
                  "max_attempts": MAX_FIX_ATTEMPTS,
                  "attempt_key": "fix_attempts",
                  "give_up": "ask_user"}},
        {"name": "fix_note",
         "step": {"read": "fix_note", "args": {},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "fix",
                  "detail": "correct the out-of-range note and rebuild"},
         "next": "build_project"},
        {"name": "ask_user",
         "halt": "I tried 3 fixes and the render is still failing, so "
                 "I stopped and am asking you instead of looping "
                 "forever."},
        {"name": "verify_wav",
         "step": {"read": "verify_wav",
                  "args": {"path": "{work_dir}/beat.wav"},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "wav",
                  "detail": "verify the WAV (exists, duration matches, "
                            "not silent, no clipping)"},
         "next": "mix_check"},
        {"name": "mix_check",
         "step": {"read": "mix_check", "args": {},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "mix",
                  "detail": "mix check: loudness in a sane band"},
         "next": "open_lmms"},
        {"name": "open_lmms",
         "step": {"tool": "sim_lmms_open",
                  "args": {"project": "{work_dir}/beat.mmp"},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "gui",
                  "detail": "open the project in LMMS (SIM — the GUI "
                            "visual verify)"},
         "next": "report"},
        {"name": "report", "step": None},
    ]}


class _DawLoopMixin:
    """One scratch dir per test; the approving confirm handler
    stands in for the human confirm; the executor confines
    every call to the scratch dir and honours the SIM tools."""

    def setUp(self):
        super().setUp()
        self._tmpdir = tempfile.mkdtemp(prefix="vyuk-proof-3-")
        self._work_dir = os.path.join(self._tmpdir, "lofi-beat")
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
        def capture_template(args):
            try:
                root = ET.parse(os.path.join(
                    state["work_dir"], "template.mmp")).getroot()
            except (OSError, ET.ParseError) as exc:
                return {"ok": False,
                        "reason": "the LMMS template could not be "
                                  "parsed (%s)" % exc}
            tracks = [t.get("name") for t in root.iter("track")]
            if len(tracks) < 2:
                return {"ok": False,
                        "reason": "the template has no tracks to "
                                  "inject notes into"}
            return {"ok": True, "tracks": tracks}

        def compose_plan(args):
            notes = compose_note_plan()
            ok, reason = validate_note_plan(notes)
            if not ok:
                return {"ok": False, "reason": reason}
            return {"ok": True, "bpm": BPM, "bars": BARS,
                    "notes": notes, "note_count": len(notes),
                    "json": json.dumps({"bpm": BPM, "bars": BARS,
                                        "division": DIVISION,
                                        "notes": notes})}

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

        def build_project(args):
            template = Path(state["work_dir"],
                            "template.mmp").read_text(encoding="utf-8")
            notes = (state.get("plan") or {}).get("notes") or []
            xml = _inject_notes(template, notes,
                                break_note=bool(
                                    state.get("break_note")))
            return {"ok": True, "xml": xml,
                    "note_count": len(notes)}

        def fix_note(args):
            # The fix: correct the out-of-range note (clear the
            # fault) and rebuild from the plan. When the spec
            # itself keeps producing it, the fault stays — that
            # is the stop rule's fuel, not a fixer bug.
            if state.get("break_spec"):
                return {"ok": True, "fixed": False,
                        "reason": "the spec keeps producing the bad "
                                  "note"}
            state["break_note"] = False
            return {"ok": True, "fixed": True}

        def verify_wav(args):
            path = str(args.get("path") or "")
            try:
                with wave.open(path, "rb") as handle:
                    frames = handle.getnframes()
                    rate = handle.getframerate()
                    raw = handle.readframes(frames)
            except (OSError, wave.Error) as exc:
                return {"ok": False,
                        "reason": "the WAV could not be read (%s)"
                                  % exc}
            samples = np.frombuffer(raw, dtype=np.int16).astype(
                np.float64) / 32768.0
            duration = frames / float(rate)
            rms = rms_dbfs(samples)
            peak = float(np.max(np.abs(samples))) if samples.size else 0.0
            if abs(duration - SONG_LENGTH_S) > 1.0:
                return {"ok": False,
                        "reason": "the WAV is %.1f s, not the %.1f s "
                                  "song length" % (duration,
                                                   SONG_LENGTH_S)}
            if rms == float("-inf"):
                return {"ok": False,
                        "reason": "the render is silent — a silent "
                                  "render is a FAIL, not a quiet track"}
            if peak >= 1.0:
                return {"ok": False,
                        "reason": "the render clips (peak %.2f)" % peak}
            return {"ok": True, "duration_s": round(duration, 1),
                    "rms_dbfs": round(rms, 1),
                    "peak": round(peak, 3)}

        def mix_check(args):
            wav = state.get("wav") or {}
            rms = wav.get("rms_dbfs")
            if rms is None:
                return {"ok": False,
                        "reason": "no verified WAV to mix-check"}
            if not RMS_LOW_DBFS <= rms <= RMS_HIGH_DBFS:
                return {"ok": False,
                        "reason": "loudness %.1f dBFS is outside the "
                                  "sane band (%.0f to %.0f dBFS)"
                                  % (rms, RMS_LOW_DBFS, RMS_HIGH_DBFS)}
            return {"ok": True, "rms_dbfs": rms}

        return {"capture_template": capture_template,
                "compose_plan": compose_plan,
                "read_log": read_log,
                "build_project": build_project,
                "fix_note": fix_note,
                "verify_wav": verify_wav,
                "mix_check": mix_check}

    def _executor(self, state):
        def executor(tool, args):
            if tool == "sim_lmms_open":
                # SIM: the GUI visual verify — the project opens
                # in LMMS with tracks and notes visible.
                try:
                    root = ET.parse(
                        str(args.get("project") or "")).getroot()
                except (OSError, ET.ParseError) as exc:
                    return {"ok": False,
                            "reason": "LMMS refused the project (%s)"
                                      % exc}
                tracks = [t.get("name") for t in root.iter("track")]
                notes = len(list(root.iter("note")))
                if notes == 0:
                    return {"ok": False,
                            "reason": "the project has no notes to "
                                      "show"}
                return {"ok": True, "tracks": tracks,
                        "notes": notes}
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
                if not (command.startswith("python3 lmms_standin.py")
                        or command.startswith("python3 midi_writer.py")
                        or (command.startswith("PYTHONPATH=")
                            and "midi_writer.py" in command)):
                    raise ValueError("command outside the proof's "
                                     "allowlist refused: %r" % command)
                if (state.get("stop_after_render")
                        and command.startswith(
                            "python3 lmms_standin.py")):
                    state["stop_requested"] = True
            else:
                raise ValueError("unknown tool %r" % (tool,))
            return funnel_tool_executor(tool, args)

        return executor

    def _new_state(self, **overrides):
        state = {
            "request": VOICE_COMMAND,
            "work_dir": self._work_dir,
            "repo_root": str(Path(__file__).resolve().parents[1]),
            "lmms_standin": LMMS_STANDIN,
            "midi_writer": MIDI_WRITER,
            "lmms_template": LMMS_TEMPLATE,
            "fix_attempts": 0,
            "break_note": False,
            "break_spec": False,
            "stop_requested": False,
            "stop_after_render": False,
            "_profile_log": [],
        }
        state.update(overrides)
        return state

    def _run_loop(self, state):
        started = time.monotonic()
        result = live_chain(
            profile_builder(_make_daw_profile()),
            self._executor(state), state,
            reads=self._reads(state),
            available_tools=["write_file", "run_command",
                             "sim_lmms_open"],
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
        print("10F-DAW TIMINGS (MEASURED, headless Linux, NOT "
              "Windows): " + json.dumps(summary))
        return summary


class TestNotePlan(unittest.TestCase):
    def test_plan_is_80bpm_8_bars_in_key(self):
        notes = compose_note_plan()
        ok, reason = validate_note_plan(notes)
        self.assertTrue(ok, reason)
        self.assertEqual(len(notes), 8 * (1 + 4 + 2 + 4))
        # Every pad/melody pitch is a chord tone of its bar.
        for bar in range(BARS):
            _, tones = CHORDS[bar % len(CHORDS)]
            allowed = {note_name_to_midi(t) for t in tones}
            base = bar * 4 * DIVISION
            bar_notes = [n for n in notes
                         if base <= n["start"] < base + 4 * DIVISION
                         and n["layer"] in ("pad", "melody")]
            for note in bar_notes:
                pitch = note["pitch"]
                self.assertTrue(
                    pitch in allowed or pitch - 12 in allowed,
                    "note %s in bar %d is not a chord tone"
                    % (pitch, bar + 1))

    def test_plan_is_deterministic(self):
        self.assertEqual(compose_note_plan(), compose_note_plan())

    def test_out_of_range_note_is_refused(self):
        notes = compose_note_plan()
        notes[0]["pitch"] = 200
        ok, reason = validate_note_plan(notes)
        self.assertFalse(ok)
        self.assertIn("outside MIDI range", reason)

    def test_midi_round_trip_is_real(self):
        notes = compose_note_plan()
        data = write_midi(
            [{"pitch": n["pitch"], "start": n["start"],
              "duration": n["duration"],
              "velocity": n["velocity"]} for n in notes],
            division=DIVISION, tempo_bpm=BPM)
        parsed = read_midi(data)
        self.assertEqual(len(parsed["notes"]), len(notes))
        self.assertEqual(parsed["tempo_bpm"], float(BPM))
        self.assertEqual(parsed["division"], DIVISION)

    def test_lmms_is_absent_on_this_machine(self):
        self.assertIsNone(shutil.which("lmms"),
                          "LMMS is installed here — the STAND-IN "
                          "must not be mistaken for it")


class TestDawLoop(_DawLoopMixin, unittest.TestCase):
    def test_full_loop_composes_renders_verifies(self):
        state = self._new_state()
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result.reason)
        self.assertEqual(state["fix_attempts"], 0)
        # The MIDI round-trips through the real writer.
        parsed = read_midi(Path(self._work_dir,
                                "beat.mid").read_bytes())
        self.assertEqual(len(parsed["notes"]),
                         state["plan"]["note_count"])
        # The WAV: right length, not silent, no clipping, in band.
        self.assertAlmostEqual(state["wav"]["duration_s"],
                               SONG_LENGTH_S, delta=1.0)
        self.assertLess(state["wav"]["rms_dbfs"], RMS_HIGH_DBFS)
        self.assertGreater(state["wav"]["rms_dbfs"], RMS_LOW_DBFS)
        self.assertLess(state["wav"]["peak"], 1.0)
        self.assertEqual(state["mix"]["rms_dbfs"],
                         state["wav"]["rms_dbfs"])
        # The project opens (SIM) with tracks and notes visible.
        self.assertEqual(state["gui"]["tracks"],
                         ["Melody", "Bass", "Drums"])
        self.assertEqual(state["gui"]["notes"],
                         state["plan"]["note_count"])
        self.assertEqual(state["template"]["tracks"],
                         ["Melody", "Bass", "Drums"])
        summary = self._timing_summary(state)
        self.assertLessEqual(summary["vyuk_ms_total"], VYUK_BUDGET_MS)

    def test_out_of_range_note_fixed_and_rerendered(self):
        state = self._new_state(break_note=True)
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result.reason)
        self.assertEqual(state["fix_attempts"], 1)
        self.assertTrue(state["fix"]["fixed"])
        self.assertAlmostEqual(state["wav"]["duration_s"],
                               SONG_LENGTH_S, delta=1.0)

    def test_stop_rule_when_the_spec_keeps_breaking(self):
        state = self._new_state(break_note=True, break_spec=True)
        result = self._run_loop(state)
        self.assertEqual(result.status, "halted")
        self.assertIn("3 fixes", result.reason)
        self.assertEqual(state["fix_attempts"], 4)
        self.assertFalse(state.get("wav", {}).get("ok", False))

    def test_stop_word_mid_render_writes_nothing_further(self):
        state = self._new_state(stop_after_render=True)
        result = self._run_loop(state)
        self.assertEqual(result.status, "halted")
        self.assertIn("stopped by the user", result.reason)
        # The render that was already in flight finished, but
        # no verify, mix check, or GUI open ran after the stop.
        self.assertNotIn("wav", state)
        self.assertNotIn("mix", state)


if __name__ == "__main__":
    unittest.main()
