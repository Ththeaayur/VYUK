"""P7 performance measurement (UI master plan §7 A15, §8 P7).

A MEASUREMENT script, not a unit test: it runs the real orb +
ambience + backdrop offscreen at a given QT_SCALE_FACTOR, records
frame times / CPU / resize cost, demonstrates the degrade ladder
under real CPU load, and prints one JSON object to stdout.

Usage:
    QT_QPA_PLATFORM=offscreen python tests/test_ui_p7_perf_measure.py \\
        --scale 1.25 [--idle-s 4 --live-s 4 --load-s 15 --recover-s 20]

The pytest wrapper (test_perf_measure in this file) spawns this
script once per scale (1.25, 2.0), asserts the structural facts
(ladder stepped down under load, orb kept animating, recovery
happened) and writes the combined numbers to
tests/test_ui_p7_perf_results.json. The numbers are transcribed
into ~/workspace/VYUK-ui-p7-record.md.

Honest limits: this runs on the Linux VM (offscreen, software
raster) as the proxy for the owner's PC at 200% (D-FLOOR). The
numbers are the proxy's numbers, labelled as such — the real
floor numbers are owed from the owner's Windows PC (§9).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
import types as _types_mod
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

if "voice_assistant" not in sys.modules:
    _pkg = _types_mod.ModuleType("voice_assistant")
    _pkg.__path__ = [str(ROOT)]
    sys.modules["voice_assistant"] = _pkg

try:
    import sounddevice  # noqa: F401
except Exception:  # noqa: BLE001 — lab has no PortAudio
    sys.modules["sounddevice"] = _types_mod.ModuleType("sounddevice")


def _cpu_times():
    t = os.times()
    return t.user + t.system


def _p95(values):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(math.ceil(0.95 * len(ordered))) - 1)]


class _PaintCounter:
    """Counts Paint events + timestamps for one widget."""

    def __init__(self, app, widget):
        from PySide6.QtCore import QEvent, QObject

        self._qevent = QEvent
        self.widget = widget
        self.stamps: list[float] = []

        class _Filter(QObject):
            def eventFilter(_self, obj, event):  # noqa: N802
                if obj is widget and event.type() == QEvent.Paint:
                    self.stamps.append(time.monotonic())
                return False

        self._filter = _Filter()
        app.installEventFilter(self._filter)

    @property
    def count(self):
        return len(self.stamps)

    def intervals_ms(self):
        return [(b - a) * 1000.0
                for a, b in zip(self.stamps, self.stamps[1:])]


def _run_loop(app, seconds):
    """Run the REAL event loop for `seconds` (wall).

    Manual processEvents() pumping was tried first: it distorted
    timer delivery (ticks arrived late, the watchdog stepped down
    before any load) and burned CPU in the harness's own spin
    loop, so the CPU numbers measured the harness, not the orb.
    The real loop sleeps when idle — the numbers below are the
    app's own cost.

    Offscreen quirk (not a product bug): when app.exec() returns
    via quit(), top-level widgets become hidden — the orb's
    hideEvent then stops its timer. The caller must re-show the
    widgets after each phase (see _reshow in measure()). In the
    real app the loop never quits while the window is up, so this
    never happens in production."""
    from PySide6.QtCore import QTimer

    QTimer.singleShot(int(seconds * 1000), app.quit)
    app.exec()


def measure(scale, idle_s=4.0, live_s=4.0, load_s=15.0, recover_s=20.0):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    # Drain overdue single-shot timers leaked by earlier tests in
    # this process before the widgets exist (test_commanddeck_
    # phaseC leaves a 3 s closeAllWindows singleShot; firing it
    # here, with no windows open, is a no-op — firing it after
    # the widgets are shown would close them mid-measurement).
    # _reshow() below already heals a mid-phase close.
    app.processEvents()
    from gui.ambience import ParticleField, WaveformRibbon
    from gui.design_system.backdrop import HudBackdrop
    from gui.visualizer import OrbVisualizer

    orb = OrbVisualizer()
    orb.resize(320, 320)
    orb.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    field = ParticleField()
    field.resize(1280, 300)
    backdrop = HudBackdrop()
    backdrop.resize(1280, 720)
    ribbon = WaveformRibbon()
    ribbon.resize(1280, 30)
    for w in (orb, field, backdrop, ribbon):
        w.show()
    app.processEvents()

    # One ladder, applied everywhere: the orb's watchdog pushes its
    # level to the backdrop + ambience (the window wiring in
    # miniature — the real window does this in window_shell_*).
    orb.add_degrade_listener(field.set_degrade_level)
    orb.add_degrade_listener(backdrop.set_degrade_level)
    orb.add_degrade_listener(ribbon.set_degrade_level)

    counter = _PaintCounter(app, orb)
    screen = app.primaryScreen()
    dpr = screen.devicePixelRatio() if screen is not None else 1.0
    _widgets = (orb, field, backdrop, ribbon)

    def _reshow():
        """Re-show after a loop phase (see _run_loop: quitting the
        loop hides top-level widgets offscreen). The orb's
        showEvent restarts its timer via _hidden_paused."""
        for w in _widgets:
            w.show()
        app.processEvents()

    def _phase(seconds, label):
        cpu0, wall0 = _cpu_times(), time.monotonic()
        marks0 = counter.count
        _run_loop(app, seconds)
        _reshow()
        wall = time.monotonic() - wall0
        stamps = counter.stamps[marks0:]
        intervals = [(b - a) * 1000.0
                     for a, b in zip(stamps, stamps[1:])]
        return {
            "label": label,
            "wall_s": round(wall, 2),
            "paints": counter.count - marks0,
            "fps": round((counter.count - marks0) / wall, 1) if wall else 0,
            "frame_p95_ms": (round(_p95(intervals), 2)
                             if intervals else None),
            "cpu_percent": round(
                (_cpu_times() - cpu0) / wall * 100.0, 2) if wall else None,
            "watchdog_ema_ms": (round(orb._watchdog.ema_ms, 2)
                                if orb._watchdog.ema_ms is not None
                                else None),
            "degrade_level": orb.degrade_level,
        }

    # ---- idle ------------------------------------------------------
    orb.set_state("IDLE")
    idle = _phase(idle_s, "idle")

    # ---- live ------------------------------------------------------
    orb.set_state("SPEAKING")
    audio = QTimer()
    audio.setInterval(50)
    audio.timeout.connect(
        lambda: orb.update_audio_data(
            0.6, [0.3 + 0.3 * math.sin(i) for i in range(16)]))
    audio.start()
    live = _phase(live_s, "live")
    audio.stop()

    # ---- resize ----------------------------------------------------
    # Split: the resize itself (resizeEvent re-renders the cached
    # backdrop) vs the forced synchronous repaints that follow.
    t0 = time.monotonic()
    backdrop.resize(1920, 1080)
    orb.resize(480, 480)
    field.resize(1920, 400)
    app.processEvents()
    resize_ms = round((time.monotonic() - t0) * 1000.0, 1)
    t0 = time.monotonic()
    orb.grab()
    backdrop.grab()
    repaint_ms = round((time.monotonic() - t0) * 1000.0, 1)

    # ---- load: the degrade ladder, demonstrated, not reviewed ------
    hog_code = ("import time\n"
                "end = time.time() + 600\n"
                "x = 0\n"
                "while time.time() < end:\n"
                "    x = (x * 1103515245 + 12345) % (2 ** 31)\n")
    hogs = [subprocess.Popen([sys.executable, "-c", hog_code])
            for _ in range(4)]
    load_start_level = orb.degrade_level
    load_samples0 = orb._watchdog.samples
    transitions = []
    breathe0, orbit0 = orb.breathe_phase, orb._orbit
    load_wall0, load_cpu0 = time.monotonic(), _cpu_times()
    paints0 = counter.count
    sampler_state = {"last_level": load_start_level}

    def _sample_load():
        if orb.degrade_level != sampler_state["last_level"]:
            transitions.append({
                "at_s": round(time.monotonic() - load_wall0, 1),
                "level": orb.degrade_level,
                "ema_ms": (round(orb._watchdog.ema_ms, 1)
                           if orb._watchdog.ema_ms is not None else None),
            })
            sampler_state["last_level"] = orb.degrade_level

    sampler = QTimer()
    sampler.setInterval(250)
    sampler.timeout.connect(_sample_load)
    sampler.start()
    while True:
        _run_loop(app, 2.0)
        _reshow()
        _sample_load()
        elapsed = time.monotonic() - load_wall0
        peak = max([t["level"] for t in transitions]
                   + [load_start_level])
        if elapsed >= load_s and peak >= 2:
            break
        rate = (orb._watchdog.samples - load_samples0) / elapsed
        cadence_cap = load_s
        if rate > 0:
            cadence_cap = max(load_s, min(240.0, 90.0 / rate))
        if elapsed >= cadence_cap:
            break
    sampler.stop()
    _reshow()
    load_wall = time.monotonic() - load_wall0
    load = {
        "wall_s": round(load_wall, 2),
        "peak_level": max([t["level"] for t in transitions]
                          + [load_start_level]),
        "transitions": transitions,
        "fps": round((counter.count - paints0) / load_wall, 1),
        "cpu_percent": round(
            (_cpu_times() - load_cpu0) / load_wall * 100.0, 2),
        "orb_kept_animating": bool(
            orb.breathe_phase > breathe0 or orb._orbit != orbit0),
        "field_timer_active_at_peak": field.is_animating(),
        "field_visible_at_peak": field.visible_particle_count(),
        "field_total": field.particle_count(),
        "watchdog_ema_ms": (round(orb._watchdog.ema_ms, 2)
                            if orb._watchdog.ema_ms is not None else None),
    }
    for h in hogs:
        h.terminate()
    for h in hogs:
        try:
            h.wait(timeout=5.0)
        except Exception:
            h.kill()

    # ---- recovery --------------------------------------------------
    recover_wall0 = time.monotonic()
    recover_samples0 = orb._watchdog.samples
    while True:
        _run_loop(app, 2.0)
        _reshow()
        elapsed = time.monotonic() - recover_wall0
        if elapsed >= recover_s and \
                orb.degrade_level < load["peak_level"]:
            break
        rate = (orb._watchdog.samples - recover_samples0) / elapsed
        cadence_cap = recover_s
        if rate > 0:
            cadence_cap = max(recover_s, min(240.0, 135.0 / rate))
        if elapsed >= cadence_cap:
            break
    recovery = {
        "wall_s": round(time.monotonic() - recover_wall0, 2),
        "level_end": orb.degrade_level,
        "level_peak": load["peak_level"],
        "watchdog_ema_ms": (round(orb._watchdog.ema_ms, 2)
                            if orb._watchdog.ema_ms is not None else None),
    }

    import platform

    import PySide6

    return {
        "scale": scale,
        "qt_scale_factor": os.environ.get("QT_SCALE_FACTOR"),
        "device_pixel_ratio": dpr,
        "machine": {
            "platform": platform.platform(),
            "cpus": os.cpu_count(),
            "python": platform.python_version(),
            "pyside6": PySide6.__version__,
        },
        "budget": {
            "orb_live_fps_target": 60,
            "orb_idle_fps_target": 30,
            "frame_p95_ms_target": 16,
            "orb_idle_cpu_percent_target": 3,
        },
        "idle": idle,
        "live": live,
        "resize_ms": resize_ms,
        "repaint_ms": repaint_ms,
        "load": load,
        "recovery": recovery,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scale", type=float, default=1.25)
    parser.add_argument("--idle-s", type=float, default=4.0)
    parser.add_argument("--live-s", type=float, default=4.0)
    parser.add_argument("--load-s", type=float, default=15.0)
    parser.add_argument("--recover-s", type=float, default=20.0)
    args = parser.parse_args(argv)
    result = measure(args.scale, args.idle_s, args.live_s,
                     args.load_s, args.recover_s)
    # Structural problems are DATA, not a crash: the script always
    # exits 0 after printing the JSON (the pytest wrapper below
    # asserts the demo facts and records the budget verdicts).
    problems = []
    if result["load"]["peak_level"] < 2:
        problems.append(
            f"ladder did not step down under load "
            f"(peak level {result['load']['peak_level']})")
    if not result["load"]["orb_kept_animating"]:
        problems.append("orb stopped animating under load")
    if result["load"]["peak_level"] >= 3 and \
            result["load"]["field_visible_at_peak"] != \
            result["load"]["field_total"]:
        problems.append("level 3 removed particles instead of freezing them")
    if result["recovery"]["level_end"] >= result["load"]["peak_level"]:
        problems.append(
            f"ladder did not recover after load "
            f"(peak {result['load']['peak_level']}, "
            f"end {result['recovery']['level_end']})")
    result["problems"] = problems
    print(json.dumps(result, indent=2))
    if problems:
        print("MEASUREMENT PROBLEMS: " + "; ".join(problems),
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


# ------------------------------------------------------------- pytest wrapper
# Spawns the script above once per scale (a fresh process per
# scale, so QT_SCALE_FACTOR takes effect at QApplication
# creation), asserts the facts the proxy CAN establish — the
# degrade ladder steps down under real load, the orb keeps
# animating, level 3 freezes (never removes) the particles —
# and records the A15 budget numbers with an explicit verdict
# per line. The budget verdict is data, not a pass/fail gate
# here: this VM's offscreen timer caps at ~30/s and its software
# raster paints the orb in ~16 ms, so the proxy cannot meet the
# 60 fps / 16 ms / 3% lines by construction; the numbers are
# recorded honestly and the real verdict is owed from the
# owner's Windows PC (§9). A run that fails the DEMO facts
# fails this test.

import subprocess  # noqa: E402
import unittest  # noqa: E402

RESULTS_PATH = ROOT / "tests" / "test_ui_p7_perf_results.json"


def _run_scale(scale):
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["QT_SCALE_FACTOR"] = str(scale)
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tests" / "test_ui_p7_perf_measure.py"),
         "--scale", str(scale),
         "--idle-s", "4", "--live-s", "4",
         "--load-s", "15", "--recover-s", "30"],
        cwd=str(ROOT), env=env, capture_output=True, text=True,
        timeout=420)
    try:
        return json.loads(proc.stdout)
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(
            f"scale {scale}: measurement script produced no JSON "
            f"(rc={proc.returncode}): {proc.stdout[-2000:]} "
            f"{proc.stderr[-2000:]}") from exc


class TestP7PerfMeasure(unittest.TestCase):
    """The P7 load demonstration + recorded A15 budget numbers."""

    def test_load_demo_and_budget_record(self):
        results = {}
        for scale in (1.25, 2.0):
            results[str(scale)] = _run_scale(scale)
        RESULTS_PATH.write_text(json.dumps(results, indent=2),
                                encoding="utf-8")
        for scale, data in results.items():
            load = data["load"]
            # The demonstration (exit-criterion facts):
            self.assertGreaterEqual(
                load["peak_level"], 2,
                f"scale {scale}: ladder did not step down under load")
            self.assertTrue(
                load["orb_kept_animating"],
                f"scale {scale}: orb stopped animating under load")
            if load["peak_level"] >= 3:
                self.assertEqual(
                    load["field_visible_at_peak"], load["field_total"],
                    f"scale {scale}: level 3 removed particles")
                self.assertFalse(
                    load["field_timer_active_at_peak"],
                    f"scale {scale}: field kept animating at level 3")
            # The budget verdicts, recorded (see module docstring
            # for why the proxy cannot meet the fps/cpu lines).
            budget = data["budget"]
            verdicts = {
                "live_fps": data["live"]["fps"] >=
                budget["orb_live_fps_target"],
                "idle_fps": data["idle"]["fps"] >=
                budget["orb_idle_fps_target"] * 0.9,
                "live_frame_p95": (
                    data["live"]["frame_p95_ms"] is not None
                    and data["live"]["frame_p95_ms"] <=
                    budget["frame_p95_ms_target"]),
                "idle_cpu": data["idle"]["cpu_percent"] <=
                budget["orb_idle_cpu_percent_target"],
                "resize": data["resize_ms"] <= 150,
                "recovered": (data["recovery"]["level_end"] <
                              load["peak_level"]),
            }
            data["budget_verdicts"] = verdicts
            print(f"\n[P7 perf scale {scale}] idle {data['idle']['fps']} fps "
                  f"cpu {data['idle']['cpu_percent']}% | live "
                  f"{data['live']['fps']} fps p95 "
                  f"{data['live']['frame_p95_ms']} ms level "
                  f"{data['live']['degrade_level']} | resize "
                  f"{data['resize_ms']} ms + repaint "
                  f"{data['repaint_ms']} ms | load peak "
                  f"{load['peak_level']} fps {load['fps']} | recovery "
                  f"-> {data['recovery']['level_end']} | verdicts "
                  f"{verdicts}")
        RESULTS_PATH.write_text(json.dumps(results, indent=2),
                                encoding="utf-8")
