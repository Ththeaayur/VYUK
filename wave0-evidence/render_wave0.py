"""Wave 0 render + motion evidence harness (plan section 4.1).

Offscreen Qt renders of the home orb (320px) and the mini orb
(92px) side by side in every state, with pixel samples at the
centre / body mid / rim / gold ring, plus motion traces (~3 s of
frames per state) proving crossfade / spring / swell / rim-breath
move smoothly, and LOD variants (lod 1 vs lod 2+thin, body
fraction 0.80 vs 0.70) so the 92 px layer calls are judged on
renders, not asserted.

Outputs (wave0-evidence/): per-state PNGs (home + mini + contact
sheet), samples.json, motion.json, and a markdown summary printed
to stdout. Run from the worktree root with the test venv:
  QT_QPA_PLATFORM=offscreen <venv>/bin/python wave0-evidence/render_wave0.py

Linux renders prove the code paints what the plan says. They do
NOT prove the Windows look; the real-Windows visual check is
still owed by the owner.
"""

import json
import math
import os
import sys
import types
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

TREE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TREE))

# The voice_assistant package shim (test_journey_gui_path precedent).
for _key, _path in (
    ("voice_assistant", str(TREE)),
    ("voice_assistant.core", str(TREE / "core")),
    ("voice_assistant.gui", str(TREE / "gui")),
):
    if _key not in sys.modules:
        _pkg = types.ModuleType(_key)
        _pkg.__path__ = [_path]
        sys.modules[_key] = _pkg

from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

OUT = Path(__file__).resolve().parent
OUT.mkdir(exist_ok=True)

STATES = [
    # (label, state, energy, bands, frames, flags)
    ("IDLE", "IDLE", 0.0, None, 120, ()),
    ("LISTENING", "LISTENING", 0.6, [0.6] * 16, 120, ()),
    ("SPEAKING", "SPEAKING", 0.8, [0.8] * 16, 120, ()),
    ("SPEAKING_QUIET", "SPEAKING", 0.0, None, 120, ()),
    ("THINKING", "THINKING", 0.0, None, 120, ()),
    ("CONNECTING", "CONNECTING", 0.0, None, 90, ()),
    ("MUTED", "IDLE", 0.0, None, 120, ("muted",)),
    ("ERROR", "ERROR", 0.0, None, 120, ()),
    ("DISCONNECTED", "DISCONNECTED", 0.0, None, 120, ()),
    ("PRIVATE", "IDLE", 0.0, None, 120, ("private",)),
]


def _app():
    return QApplication.instance() or QApplication([])


def _settle(orb, state, energy, bands, frames, flags):
    orb.set_state(state)
    orb.update_audio_data(energy, bands)
    if "muted" in flags:
        orb.set_muted(True)
    if "private" in flags:
        orb.set_private_mode(True)
    for _ in range(frames):
        orb._animate_frame(dt=1.0 / 60.0)
    # NOTE: flags are cleared by the caller AFTER the grab — the
    # muted badge / dim and the private grey ring are paint-time
    # reads of the flags, so clearing them first would render the
    # wrong state.


def _clear(orb, flags):
    """Restore a reused orb after a flagged render: clear the
    flags and ease the palette back for the next state."""
    if "muted" in flags:
        orb.set_muted(False)
    if "private" in flags:
        orb.set_private_mode(False)
    for _ in range(120):
        orb._animate_frame(dt=1.0 / 60.0)


def _sample(img, cx, cy, dx, dy, patch=2):
    """Mean colour over a small patch (single pixels land on
    blobs / mesh lines / particles, so a point sample is noise;
    the patch mean reads the body)."""
    rs = gs = bs = aas = n = 0
    for y in range(int(round(cy + dy)) - patch,
                   int(round(cy + dy)) + patch + 1):
        for x in range(int(round(cx + dx)) - patch,
                       int(round(cx + dx)) + patch + 1):
            x = max(0, min(img.width() - 1, x))
            y = max(0, min(img.height() - 1, y))
            c = img.pixelColor(x, y)
            rs += c.red()
            gs += c.green()
            bs += c.blue()
            aas += c.alpha()
            n += 1
    return [rs // n, gs // n, bs // n, aas // n]


def _sample_ring(img, cx, cy, body_r):
    """The gold ring: the warmest pixel (max R-B; amber is warm,
    teal is cold, grey is neutral) anywhere in the 1.00–1.12R
    annulus, plus its radius. The ring stroke is 2 px wide, so a
    fixed-angle grid can miss its centre — the annulus scan
    cannot."""
    best = None
    best_r = 0.0
    r0, r1 = int(body_r * 1.00), int(body_r * 1.12) + 1
    for y in range(int(cy) - r1, int(cy) + r1 + 1):
        for x in range(int(cx) - r1, int(cx) + r1 + 1):
            r = math.hypot(x - cx, y - cy)
            if r < r0 or r > r1:
                continue
            x = max(0, min(img.width() - 1, x))
            y = max(0, min(img.height() - 1, y))
            c = img.pixelColor(x, y)
            warm = c.red() - c.blue()
            if best is None or warm > best[4]:
                best = [c.red(), c.green(), c.blue(), c.alpha(), warm]
                best_r = r / body_r
    return best[:4], round(best_r, 2)


def _grab(orb):
    pix = orb.grab()
    return pix.toImage()


def _scale3(img):
    """Nearest-neighbour 3x upscale for legibility in contact sheets."""
    out = QImage(img.width() * 3, img.height() * 3,
                 QImage.Format_ARGB32)
    out.fill(QColor(16, 20, 26, 255))
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    for y in range(img.height()):
        for x in range(img.width()):
            p.fillRect(x * 3, y * 3, 3, 3, img.pixelColor(x, y))
    p.end()
    return out


def _sheet(home_img, mini_img, label):
    sheet = QImage(320 + 16 + 276, 320, QImage.Format_ARGB32)
    sheet.fill(QColor(16, 20, 26, 255))
    p = QPainter(sheet)
    p.drawImage(0, 0, home_img)
    p.drawImage(320 + 16, 22, _scale3(mini_img))
    p.end()
    return sheet


def main():
    _app()
    from gui.mini_orb import MiniOrb, _AuraMiniCanvas
    from gui.visualizer import OrbVisualizer

    home = OrbVisualizer()
    home.timer.stop()
    home.resize(320, 320)
    home.show()
    mini = _AuraMiniCanvas()
    mini.timer.stop()
    mini.resize(92, 92)
    mini.show()

    samples = {}
    for label, state, energy, bands, frames, flags in STATES:
        _settle(home, state, energy, bands, frames, flags)
        _settle(mini, state, energy, bands, frames, flags)
        h_img = _grab(home)
        m_img = _grab(mini)
        _clear(home, flags)
        _clear(mini, flags)
        h_img.save(str(OUT / f"home_{label}.png"))
        m_img.save(str(OUT / f"mini_{label}.png"))
        _sheet(h_img, m_img, label).save(str(OUT / f"sheet_{label}.png"))
        # Body radii: home legacy aura R = painted_min * 0.34;
        # mini R = half * 0.80 (times the live paint scale).
        h_r = (320 - 40) * 0.34 * home._paint_scale(
            min(1.0, home.current_energy))
        m_r = 46.0 * 0.80 * mini._paint_scale(
            min(1.0, mini.current_energy))
        h_ring, h_ring_r = _sample_ring(h_img, 160, 160, h_r)
        m_ring, m_ring_r = _sample_ring(m_img, 46, 46, m_r)
        samples[label] = {
            "home": {
                "centre": _sample(h_img, 160, 160, 0, 0),
                "body_mid": _sample(h_img, 160, 160, 0.55 * h_r, 0),
                "rim": _sample(h_img, 160, 160, 0.95 * h_r, 0),
                "gold_ring": h_ring,
                "gold_ring_r": h_ring_r,
                "body_r": round(h_r, 1),
            },
            "mini": {
                "centre": _sample(m_img, 46, 46, 0, 0),
                "body_mid": _sample(m_img, 46, 46, 0.55 * m_r, 0),
                "rim": _sample(m_img, 46, 46, 0.95 * m_r, 0),
                "gold_ring": m_ring,
                "gold_ring_r": m_ring_r,
                "body_r": round(m_r, 1),
            },
        }
        print(f"{label:16s} home body_mid={samples[label]['home']['body_mid']} "
              f"ring={samples[label]['home']['gold_ring']} | "
              f"mini body_mid={samples[label]['mini']['body_mid']} "
              f"ring={samples[label]['mini']['gold_ring']}")

    (OUT / "samples.json").write_text(json.dumps(samples, indent=2))

    # ---- motion traces: ~3 s of 60 fps frames per state ------------
    motion = {}
    for state, energy in (("IDLE", 0.0), ("LISTENING", 0.6),
                          ("SPEAKING", 0.8), ("CONNECTING", 0.0)):
        orb = _AuraMiniCanvas()
        orb.timer.stop()
        orb.resize(92, 92)
        orb.set_state("IDLE")
        orb.update_audio_data(0.0)
        for _ in range(60):
            orb._animate_frame(dt=1.0 / 60.0)
        orb.set_state(state)
        orb.update_audio_data(energy, [energy] * 16 if energy else None)
        trace = []
        for i in range(180):
            orb._animate_frame(dt=1.0 / 60.0)
            trace.append({
                "f": i,
                "aur_energy": round(orb._aur_energy, 3),
                "swell": round(orb._aur_swell, 3),
                "rim_breath": round(orb._aur_rim_breath, 3),
                "cur_mid": [round(v) for v in orb._cur_mid],
                "orbit": round(orb._orbit, 1),
                "breathe": round(orb.breathe_phase, 3),
                "timer_ms": orb.timer.interval(),
            })
        motion[state] = trace
        # Smoothness is per FRAME: the largest single-frame move
        # of the energy spring and of the crossfaded palette.
        e_jumps = [abs(trace[i + 1]["aur_energy"] - trace[i]["aur_energy"])
                   for i in range(len(trace) - 1)]
        c_jumps = [max(abs(trace[i + 1]["cur_mid"][j] - trace[i]["cur_mid"][j])
                       for j in range(3))
                   for i in range(len(trace) - 1)]
        print(f"motion {state:11s} frames={len(trace)} "
              f"max_spring_step={max(e_jumps):.3f} "
              f"max_palette_step={max(c_jumps):.1f} "
              f"swell_peak={max(t['swell'] for t in trace):.2f} "
              f"rim_peak={max(t['rim_breath'] for t in trace):.2f} "
              f"timer_ms={trace[0]['timer_ms']}")
    (OUT / "motion.json").write_text(json.dumps(motion, indent=2))

    # ---- palette crossfade across a state change ------------------
    # The traces above start settled; the crossfade itself must be
    # watched across a change: IDLE -> ERROR (teal -> red) must ease
    # over frames, never snap in one frame.
    orb = _AuraMiniCanvas()
    orb.timer.stop()
    orb.resize(92, 92)
    orb.set_state("IDLE")
    for _ in range(120):
        orb._animate_frame(dt=1.0 / 60.0)
    orb.set_state("ERROR")
    steps = []
    prev = list(orb._cur_mid)
    for i in range(60):
        orb._animate_frame(dt=1.0 / 60.0)
        cur = list(orb._cur_mid)
        steps.append(max(abs(cur[j] - prev[j]) for j in range(3)))
        prev = cur
    print(f"crossfade IDLE->ERROR max per-frame channel step: "
          f"{max(steps):.1f} (start mid={[round(v) for v in orb._cur_mid]} "
          f"after 60f, target={[round(v) for v in orb._target_palette()[1]]})")
    print(f"crossfade first 5 steps: {[round(s, 1) for s in steps[:5]]}, "
          f"last 5: {[round(s, 1) for s in steps[-5:]]}")

    # ---- timer rates per state --------------------------------------
    for state in ("IDLE", "DISCONNECTED", "LISTENING", "SPEAKING"):
        orb = _AuraMiniCanvas()
        orb.set_state(state)
        print(f"timer {state:13s} interval={orb.timer.interval()} ms")
        orb.timer.stop()

    # ---- LOD variants (direct _paint_aura on images) ---------------
    for lod, thin, frac, tag in (
            (2, True, 0.80, "lod2_thin"),
            (1, True, 0.80, "lod1_thin"),
            (1, False, 0.80, "lod1_full"),
            (2, True, 0.70, "lod2_thin_r70")):
        for state, energy in (("IDLE", 0.0), ("LISTENING", 0.6)):
            orb = _AuraMiniCanvas()
            orb.timer.stop()
            orb.resize(92, 92)
            orb.set_state(state)
            orb.update_audio_data(energy, [energy] * 16 if energy else None)
            for _ in range(90):
                orb._animate_frame(dt=1.0 / 60.0)
            img = QImage(92, 92, QImage.Format_ARGB32)
            img.fill(0)
            p = QPainter(img)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            hi, mid, edge = orb._colors()
            en = min(1.0, orb.current_energy)
            scale = orb._paint_scale(en)
            if orb._ripples:
                orb._paint_ripples(p, 46.0, 46.0, scale, mid)
            if orb._is("LISTENING"):
                orb._paint_spectrum_ring(p, 46.0, 46.0, hi, mid)
            orb._paint_aura(p, 46.0, 46.0, 46.0 * frac * scale,
                            hi, mid, edge, en, lod=lod, mesh_thin=thin)
            p.end()
            img.save(str(OUT / f"mini_{tag}_{state}.png"))
            painted = sum(1 for x in range(92) for y in range(92)
                          if img.pixelColor(x, y).alpha() > 0)
            print(f"variant {tag:14s} {state:10s} painted_px={painted}")

    # ---- mesh on/off pixel proof (mesh must paint something) -------
    orb = _AuraMiniCanvas()
    orb.timer.stop()
    orb.resize(92, 92)
    orb.set_state("IDLE")
    for _ in range(90):
        orb._animate_frame(dt=1.0 / 60.0)
    counts = {}
    for thin in (False, True):
        img = QImage(92, 92, QImage.Format_ARGB32)
        img.fill(0)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        hi, mid, edge = orb._colors()
        orb._paint_aura(p, 46.0, 46.0, 46.0 * 0.80, hi, mid, edge,
                        0.0, lod=2, mesh_thin=thin)
        p.end()
        counts[thin] = img
        img.save(str(OUT / f"mini_mesh_{'thin' if thin else 'off'}.png"))
    diff = sum(
        1 for x in range(92) for y in range(92)
        if counts[True].pixelColor(x, y) != counts[False].pixelColor(x, y))
    print(f"mesh pixel diff (thin vs off): {diff} px")

    # ---- MiniOrb widget sanity (composition, not bare canvas) ------
    widget = MiniOrb()
    widget.show()
    widget.set_state("IDLE")
    for _ in range(60):
        widget.visualizer._animate_frame(dt=1.0 / 60.0)
    widget.grab().toImage().save(str(OUT / "miniorb_widget_IDLE.png"))
    print("MiniOrb widget grab saved; size:",
          widget.size().width(), "x", widget.size().height())
    print("evidence dir:", OUT)


if __name__ == "__main__":
    main()
