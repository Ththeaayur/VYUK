import os
import random
import sys
import time
import types
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if "voice_assistant" not in sys.modules:
    pkg = types.ModuleType("voice_assistant")
    pkg.__path__ = [str(ROOT)]
    sys.modules["voice_assistant"] = pkg

try:
    from PySide6.QtCore import QPointF, QRectF
    from PySide6.QtWidgets import QApplication
    _QT = True
except Exception:
    _QT = False

from gui.memory_web_graph import _plan_label_rects, build_graph, seed_positions


def _facts(n):
    return [{"id": f"f{i}", "key": f"k{i}",
             "value": f"value number {i} about the user",
             "category": ["general", "work", "health", "family"][i % 4],
             "updated_at": f"2026-12-0{i % 9 + 1}"} for i in range(n)]


def _entries(rng, n, spread=400.0):
    out = []
    for i in range(n):
        x = rng.uniform(0, spread)
        y = rng.uniform(0, spread)
        w = rng.uniform(30, 160)
        kind = rng.choice(["you", "hub", "fact"])
        out.append({
            "id": f"n{i}",
            "priority": 0 if kind == "you" else 1 if kind == "hub" else 4,
            "degree": rng.randint(0, 5),
            "rect": QRectF(x - w / 2, y + 8, w, 16),
            "alt_rect": QRectF(x - w / 2, y - 24, w, 16)
            if kind == "hub" else None,
            "force": kind == "you",
            "sticky": kind == "hub",
        })
    return out


def _obstacles(rng, n, spread=400.0):
    return [(QPointF(rng.uniform(0, spread), rng.uniform(0, spread)),
             rng.uniform(4, 18), f"n{rng.randrange(n)}")
            for _ in range(n)]


class PlannerInvariantTests(unittest.TestCase):
    def test_placed_rects_never_collide(self):
        rng = random.Random(20261209)
        for _ in range(30):
            n = rng.choice([5, 20, 60, 120, 150])
            entries = _entries(rng, n)
            obs = _obstacles(rng, n) if rng.random() < 0.8 else None
            placed = _plan_label_rects(entries, obstacles=obs)
            by_id = {e["id"]: e for e in entries}
            free = [nid for nid in placed
                    if not by_id[nid]["force"] and not by_id[nid]["sticky"]]
            for i in range(len(free)):
                for j in range(i + 1, len(free)):
                    self.assertFalse(
                        placed[free[i]].adjusted(-2, -2, 2, 2).intersects(
                            placed[free[j]]),
                        f"placed rects {free[i]} and {free[j]} collide")

    def test_placed_rects_clear_non_own_discs(self):
        rng = random.Random(77)
        for _ in range(30):
            n = rng.choice([20, 60, 120])
            entries = _entries(rng, n)
            obs = _obstacles(rng, n)
            placed = _plan_label_rects(entries, obstacles=obs)
            by_id = {e["id"]: e for e in entries}
            for nid, rect in placed.items():
                entry = by_id[nid]
                if entry["force"] or entry["sticky"]:
                    continue
                for centre, radius, owner in obs:
                    if owner == nid:
                        continue
                    cx = min(max(centre.x(), rect.left()), rect.right())
                    cy = min(max(centre.y(), rect.top()), rect.bottom())
                    dist2 = (centre.x() - cx) ** 2 + (centre.y() - cy) ** 2
                    self.assertGreaterEqual(dist2, (radius + 6.0) ** 2,
                                            f"{nid} violates disc clearance")

    def test_forced_entries_always_placed(self):
        rng = random.Random(5)
        entries = _entries(rng, 60)
        placed = _plan_label_rects(entries, obstacles=_obstacles(rng, 60))
        for entry in entries:
            if entry["force"]:
                self.assertIn(entry["id"], placed)

    def test_placed_rect_is_rect_alt_or_slide(self):
        rng = random.Random(9)
        entries = _entries(rng, 60)
        placed = _plan_label_rects(entries, obstacles=_obstacles(rng, 60))
        by_id = {e["id"]: e for e in entries}
        for nid, rect in placed.items():
            entry = by_id[nid]
            base = entry["rect"]
            alt = entry.get("alt_rect")
            ok = (rect == base
                  or (alt is not None and rect == alt)
                  or (rect.y() == base.y()
                      and rect.height() == base.height()
                      and abs(rect.x() - base.x()) <= 40.0)
                  or (alt is not None and rect.y() == alt.y()
                      and rect.height() == alt.height()
                      and abs(rect.x() - alt.x()) <= 40.0))
            self.assertTrue(ok, f"{nid} placed at an unexpected rect")

    def test_deterministic(self):
        rng = random.Random(11)
        entries = _entries(rng, 120)
        obs = _obstacles(rng, 120)
        first = _plan_label_rects(entries, obstacles=obs)
        second = _plan_label_rects(entries, obstacles=obs)
        self.assertEqual(set(first), set(second))
        for key in first:
            self.assertEqual(first[key], second[key])

    def test_dense_field_stays_within_budget(self):
        rng = random.Random(7)
        entries = _entries(rng, 150)
        obs = _obstacles(rng, 150)
        _plan_label_rects(entries, obstacles=obs)
        start = time.perf_counter()
        _plan_label_rects(entries, obstacles=obs)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        self.assertLess(elapsed_ms, 200.0,
                        f"150-entry plan took {elapsed_ms:.1f}ms")


@unittest.skipUnless(_QT, "Qt unavailable")
class CanvasPaintTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _canvas(self, n):
        from gui.memory_web_canvas2d import MemoryWeb2DCanvas
        canvas = MemoryWeb2DCanvas()
        canvas.resize(800, 600)
        canvas.show()
        canvas.set_facts(_facts(n))
        canvas._settled = True
        self.app.processEvents()
        return canvas

    def test_settled_paint_within_budget(self):
        canvas = self._canvas(120)
        for _ in range(3):
            canvas.grab()
        times = []
        for _ in range(5):
            start = time.perf_counter()
            canvas.grab()
            times.append((time.perf_counter() - start) * 1000.0)
        mean_ms = sum(times) / len(times)
        self.assertLess(mean_ms, 150.0,
                        f"120-fact paint mean {mean_ms:.1f}ms")
        canvas.hide()
        canvas.deleteLater()
        self.app.processEvents()

    def test_plan_cached_across_identical_paints(self):
        import gui.memory_web_canvas2d as canvas_mod
        canvas = self._canvas(120)
        calls = {"n": 0}
        orig = canvas_mod._plan_label_rects

        def counting(entries, obstacles=None):
            calls["n"] += 1
            return orig(entries, obstacles=obstacles)

        canvas_mod._plan_label_rects = counting
        try:
            canvas._label_plan_cache = None
            canvas.grab()
            self.app.processEvents()
            canvas.grab()
            self.app.processEvents()
            self.assertEqual(calls["n"], 1)
        finally:
            canvas_mod._plan_label_rects = orig
        canvas.hide()
        canvas.deleteLater()
        self.app.processEvents()

    def test_plan_recomputed_after_move_and_after_facts(self):
        import gui.memory_web_canvas2d as canvas_mod
        canvas = self._canvas(120)
        calls = {"n": 0}
        orig = canvas_mod._plan_label_rects

        def counting(entries, obstacles=None):
            calls["n"] += 1
            return orig(entries, obstacles=obstacles)

        canvas_mod._plan_label_rects = counting
        try:
            canvas._label_plan_cache = None
            canvas.grab()
            self.app.processEvents()
            first_key = next(iter(canvas._pos))
            canvas._pos[first_key] = [canvas._pos[first_key][0] + 5.0,
                                      canvas._pos[first_key][1]]
            canvas.grab()
            self.app.processEvents()
            self.assertEqual(calls["n"], 2)
            canvas.set_facts(_facts(120))
            canvas._settled = True
            self.app.processEvents()
            canvas.grab()
            self.app.processEvents()
            self.assertEqual(calls["n"], 3)
        finally:
            canvas_mod._plan_label_rects = orig
        canvas.hide()
        canvas.deleteLater()
        self.app.processEvents()

    def test_plan_key_changes_with_zoom(self):
        canvas = self._canvas(20)
        before = canvas._label_plan_key()
        canvas._zoom = canvas._zoom * 1.5
        after = canvas._label_plan_key()
        self.assertNotEqual(before, after)
        canvas.hide()
        canvas.deleteLater()
        self.app.processEvents()

    def test_world_to_screen_fit_matches_computed(self):
        canvas = self._canvas(20)
        fit = canvas._fit_scale()
        for node_id, xy in list(canvas._pos.items())[:10]:
            a = canvas.world_to_screen(xy[0], xy[1])
            b = canvas.world_to_screen(xy[0], xy[1], fit)
            self.assertEqual((a.x(), a.y()), (b.x(), b.y()))
        canvas.hide()
        canvas.deleteLater()
        self.app.processEvents()

    def test_settle_finishes_within_budget(self):
        canvas = self._canvas(120)
        canvas._timer.stop()
        canvas._settled = False
        canvas._ticks = 0
        start = time.perf_counter()
        ticks = 0
        while not canvas._settled and ticks < 40:
            canvas._on_tick()
            self.app.processEvents()
            ticks += 1
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        self.assertTrue(canvas._settled, "web did not settle")
        self.assertLess(elapsed_ms, 8000.0,
                        f"120-fact settle took {elapsed_ms:.0f}ms")
        canvas.hide()
        canvas.deleteLater()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
