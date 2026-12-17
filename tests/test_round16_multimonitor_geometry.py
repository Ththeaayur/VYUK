import math
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
TREE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TREE))
_ADDED = []


def setUpModule():
    for key, path in (("voice_assistant", TREE),
                      ("voice_assistant.core", TREE / "core"),
                      ("voice_assistant.gui", TREE / "gui")):
        if key not in sys.modules:
            module = types.ModuleType(key)
            module.__path__ = [str(path)]
            sys.modules[key] = module
            _ADDED.append(key)


def tearDownModule():
    for key in _ADDED:
        sys.modules.pop(key, None)
    _ADDED.clear()


LAYOUT = [
    {"index": 1, "x": 0, "y": 0, "width": 1920, "height": 1080,
     "primary": True},
    {"index": 2, "x": -1920, "y": -200, "width": 1920,
     "height": 1080, "primary": False},
]


class _Backend:
    backend_name = "fake"

    def __init__(self, outputs=None, frame_shape=None):
        self._outputs = outputs if outputs is not None else LAYOUT
        self.frame_shape = frame_shape
        self.loop_frame = None
        self.stopped = False

    def outputs(self):
        return [dict(o) for o in self._outputs]

    def grab_frame(self, output, region):
        import numpy as np

        if self.frame_shape is not None:
            return np.zeros(self.frame_shape, dtype=np.uint8)
        left, top, right, bottom = region
        return np.zeros((bottom - top, right - left, 3),
                        dtype=np.uint8)

    def grab_virtual(self, bbox):
        import numpy as np

        if self.frame_shape is not None:
            return np.zeros(self.frame_shape, dtype=np.uint8)
        left, top, right, bottom = bbox
        return np.zeros((bottom - top, right - left, 3),
                        dtype=np.uint8)

    def start_loop(self, output, region, target_fps):
        self.loop_region = region

    def latest_loop_frame(self):
        return self.loop_frame

    def stop_loop(self):
        self.stopped = True

    def is_loop_running(self):
        return not self.stopped


class CaptureFrameGeometryTests(unittest.TestCase):
    def setUp(self):
        from core import capture_guard

        capture_guard.set_windows_probe(lambda: [])
        self.addCleanup(capture_guard.clear_windows_probe)

    def test_frame_size_mismatch_refused(self):
        from core.desktop import screen_capture as sc

        backend = _Backend(frame_shape=(10, 10, 3))
        result = sc.grab(2, (0, 0, 1920, 1080), backend=backend)
        self.assertFalse(result["ok"])
        self.assertIn("display arrangement may have changed",
                      result["reason"])
        result = sc.grab_virtual((-1920, -200, 0, 880),
                                 backend=backend)
        self.assertFalse(result["ok"])
        self.assertIn("refused rather than mapped wrong",
                      result["reason"])

    def test_exact_frame_still_grabs_negative_monitor(self):
        from core.desktop import screen_capture as sc

        result = sc.grab_virtual((-1920, -200, 0, 880),
                                 backend=_Backend())
        self.assertTrue(result["ok"], result["reason"])
        self.assertEqual(result["monitor"], 2)
        self.assertEqual((result["width"], result["height"]),
                         (1920, 1080))

    def test_malformed_outputs_refused_not_renumbered(self):
        from core.desktop import screen_capture as sc

        for outputs in (
                [dict(LAYOUT[0]), dict(LAYOUT[0])],
                [dict(LAYOUT[0], width=0)],
                [dict(LAYOUT[0], width=math.inf)],
                [dict(LAYOUT[0], x=True)],
                [{"index": 1, "x": 0, "y": 0}],
                "not-a-list",
        ):
            with self.subTest(outputs=outputs):
                result = sc.list_monitors(
                    backend=_Backend(outputs=outputs))
                self.assertFalse(result["ok"])
                result = sc.grab(1, backend=_Backend(
                    outputs=outputs))
                self.assertFalse(result["ok"])

    def test_coordinate_validation(self):
        from core.desktop import screen_capture as sc

        for bbox in ((0, 0, math.inf, 100), (True, 0, 100, 100),
                     (0.5, 0, 100, 100), (0, 0, 100, math.nan)):
            with self.subTest(bbox=bbox):
                rect, err = sc._validate_virtual_bbox(LAYOUT, bbox)
                self.assertIsNone(rect)
                self.assertIn("whole numbers", err)
        rect, err = sc._validate_virtual_bbox(
            LAYOUT, (-1920.0, -200.0, 0.0, 880.0))
        self.assertEqual(rect, (-1920, -200, 0, 880))
        self.assertIsNone(err)
        for monitor in (True, 1.9, math.inf, "1.9"):
            with self.subTest(monitor=monitor):
                value, err = sc._validate_monitor(LAYOUT, monitor)
                self.assertIsNone(value)
                self.assertIn("whole number", err)
        self.assertEqual(sc._validate_monitor(LAYOUT, 2.0), (2, None))
        self.assertEqual(sc._validate_monitor(LAYOUT, "2"), (2, None))

    def test_loop_monitor_unplug_stops_instead_of_stale_frame(self):
        import numpy as np

        from core.desktop import screen_capture as sc

        backend = _Backend()
        started = sc.start_capture(monitor=2, backend=backend)
        self.assertTrue(started["ok"], started["reason"])
        self.addCleanup(sc.stop_capture)
        backend.loop_frame = (
            np.zeros((1080, 1920, 3), dtype=np.uint8), 123.0)
        backend._outputs = [LAYOUT[0]]
        sc._LOOP["guard_checked_at"] = 0
        result = sc.latest_frame(backend=backend)
        self.assertFalse(result["ok"])
        self.assertIn("no longer present", result["reason"])
        self.assertTrue(backend.stopped)
        self.assertIsNone(sc._LOOP["backend"])

    def test_platform_crop_outside_frame_refused_not_padded(self):
        from PIL import Image

        from core.desktop import screen_capture as sc

        backend = sc._PlatformBackend.__new__(sc._PlatformBackend)
        backend._backend = types.SimpleNamespace(
            virtual_screen_bounds=lambda: (-1920, -200, 1919, 1079))
        image = Image.new("RGB", (3840, 1280))
        frame = backend._crop_array(image, -1920, -200, 0, 880)
        self.assertEqual(frame.shape, (1080, 1920, 3))
        with self.assertRaises(sc.CaptureFailed):
            backend._crop_array(image, -2000, -200, 0, 880)


class CursorGeometryTests(unittest.TestCase):
    def test_fence_non_finite_passes_through_never_crashes(self):
        from core.desktop import cursor_geometry as cg

        bounds = (-1920, -200, 1919, 1079)
        self.assertEqual(cg._fence_point(math.inf, 5, bounds=bounds),
                         (math.inf, 5))
        result = cg._fence_point(math.nan, 5, bounds=bounds)
        self.assertTrue(math.isnan(result[0]))
        self.assertEqual(cg._fence_point(-5000, 5000, bounds=bounds),
                         (-1920, 1079))

    def test_resolve_target_rejects_non_finite_and_fractional(self):
        from core.desktop import cursor_glide as gl

        size = (3840, 1280)
        for kwargs in ({"fx": math.nan, "fy": 0.5},
                       {"fx": math.inf, "fy": 0.5},
                       {"fx": True, "fy": 0.5},
                       {"x": math.inf, "y": 5},
                       {"x": 10.9, "y": 5},
                       {"x": True, "y": 5},
                       {"relative": {"dx": math.inf, "dy": 0}},
                       {"relative": {"dx": 1.5, "dy": 0}}):
            with self.subTest(kwargs=kwargs):
                with mock.patch.object(
                        gl, "_virtual_bounds",
                        return_value=(-1920, -200, 1919, 1079)):
                    tx, ty, problem = gl._resolve_target(
                        size, (0, 0), **kwargs)
                self.assertIsNone(tx)
                self.assertTrue(problem)

    def test_resolve_fraction_negative_origin(self):
        from core.desktop import cursor_glide as gl

        with mock.patch.object(
                gl, "_virtual_bounds",
                return_value=(-1920, -200, 1919, 1079)):
            self.assertEqual(
                gl._resolve_target((3840, 1280), (0, 0),
                                   fx=0.0, fy=0.0),
                (-1920, -200, None))
            self.assertEqual(
                gl._resolve_target((3840, 1280), (0, 0),
                                   fx=1.0, fy=1.0),
                (1919, 1079, None))

    def test_plan_path_rejects_non_finite(self):
        from core.desktop import cursor_glide as gl

        for args in ((0, 0, math.inf, 5, 0.5),
                     (0, 0, 500, 5, math.nan),
                     (0, 0, 500, 5, math.inf),
                     (True, 0, 500, 5, 0.5)):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    gl._plan_path(*args)
        path = gl._plan_path(-1000, -100, 1000, 500, 0.5)
        self.assertEqual(path[-1][:2], (1000, 500))

    def test_glide_through_primary_corner_not_failsafe(self):
        from core.desktop import cursor_glide as gl

        positions = iter([(60, 0), (30, 0), (2, 0), (-30, 0)])
        placed = []
        mouse = object()
        with mock.patch.object(gl, "_virtual_bounds",
                               return_value=(-1920, -200, 1919, 1079)), \
                mock.patch.object(
                    gl, "_read_position",
                    side_effect=lambda _m: next(positions)), \
                mock.patch.object(
                    gl, "_set_position",
                    side_effect=lambda _m, x, y: placed.append((x, y))):
            abort = gl._follow_path(
                mouse, [(30, 0, 0.0), (2, 0, 0.0), (-30, 0, 0.0)])
        self.assertIsNone(abort)
        self.assertEqual(placed, [(30, 0), (2, 0), (-30, 0)])

    def test_glide_virtual_corner_still_failsafe(self):
        from core.desktop import cursor_glide as gl

        positions = iter([(-1800, -100), (-1919, -199)])
        mouse = object()
        with mock.patch.object(gl, "_virtual_bounds",
                               return_value=(-1920, -200, 1919, 1079)), \
                mock.patch.object(
                    gl, "_read_position",
                    side_effect=lambda _m: next(positions)), \
                mock.patch.object(gl, "_set_position",
                                  side_effect=lambda *_a: None):
            abort = gl._follow_path(mouse, [(-1700, -100, 0.0)])
        self.assertIsNotNone(abort)


class MonitorTableTests(unittest.TestCase):
    def base(self, **extra):
        monitor = {"monitor_id": "DISPLAY2", "left": -1920,
                   "top": -200, "width": 1920, "height": 1080,
                   "primary": False, "scale": 1.5}
        monitor.update(extra)
        return monitor

    def test_infinite_scale_unreadable_and_refuses(self):
        from core.desktop import monitors as mon

        self.assertEqual(mon.format_scale(math.inf), "unreadable")
        self.assertEqual(mon.format_scale(True), "unreadable")
        point, refusal = mon.norm1000_to_physical(
            500, 500, self.base(scale=math.inf),
            (-1920, -200, 1919, 1079))
        self.assertIsNone(point)
        self.assertIn("unreadable scale", refusal)

    def test_conversion_non_finite_refuses(self):
        from core.desktop import monitors as mon

        for fn, args in (
                (mon.logical_to_physical, (math.inf, 5)),
                (mon.logical_to_physical, (math.nan, 5)),
                (mon.physical_to_logical, (math.inf, 5)),
                (mon.physical_to_logical, (10.5, 5))):
            with self.subTest(fn=fn.__name__, args=args):
                point, refusal = fn(*args, self.base())
                self.assertIsNone(point)
                self.assertTrue(refusal)
        ok, refusal = mon.validate_on_monitor(
            True, 5, self.base())
        self.assertFalse(ok)
        self.assertTrue(refusal)

    def test_place_rect_degenerate_work_area_refuses(self):
        from core.desktop import monitors as mon

        target = self.base(
            left=0, top=0, work_left=100, work_top=100,
            work_right=100, work_bottom=100)
        rect, refusal = mon.place_rect_on_monitor(
            (-1800, -100, -900, 400), self.base(), target)
        self.assertIsNone(rect)
        self.assertIn("work area", refusal)

    def test_canonical_sort_drops_non_positive_size(self):
        from core.desktop import monitors as mon

        table = mon.canonical_sort([
            self.base(),
            self.base(monitor_id="BAD", width=-1920),
            self.base(monitor_id="BAD2", height=0),
        ])
        self.assertEqual([m["monitor_id"] for m in table],
                         ["DISPLAY2"])
        self.assertEqual(
            mon.virtual_bounds(table), (-1920, -200, -1, 879))


class CompanionFrameTests(unittest.TestCase):
    def drive(self, body, rect):
        from core import companion as comp
        from core.desktop import cursor_input as ci

        calls = []

        def fake_funnel(name, args):
            calls.append((name, dict(args)))
            return {"result": "ok"}, 200

        handler = comp._CompanionHandler.__new__(
            comp._CompanionHandler)
        session = types.SimpleNamespace(
            frame_size=(1024, 341), frame_rect=rect)
        handler.server = types.SimpleNamespace(session=session)
        handler._require_session = lambda: object()
        handler._read_json = lambda: body
        sent = {}
        handler._send_json = (
            lambda payload, status=200, headers=None: sent.update(
                payload=payload, status=status))
        with mock.patch.object(comp, "_funnel_call", fake_funnel), \
                mock.patch.object(ci, "_read_cursor_position",
                                  lambda: (0, 0)):
            handler._post_touch()
        return sent, calls

    def test_tap_maps_through_true_rect_not_image_size(self):
        sent, calls = self.drive(
            {"action": "click", "fx": 0.25, "fy": 0.5},
            (-1920, -200, 3840, 1280))
        self.assertEqual(sent["status"], 200)
        self.assertEqual(calls[0][1]["x"], -1920 + round(0.25 * 3839))
        self.assertEqual(calls[0][1]["y"], -200 + round(0.5 * 1279))

    def test_tap_edges_land_on_virtual_edges(self):
        _sent, calls = self.drive(
            {"action": "click", "fx": 1.0, "fy": 1.0},
            (-1920, -200, 3840, 1280))
        self.assertEqual((calls[0][1]["x"], calls[0][1]["y"]),
                         (1919, 1079))
        _sent, calls = self.drive(
            {"action": "scroll", "amount": 3, "fx": 0.0, "fy": 0.0},
            (-1920, -200, 3840, 1280))
        self.assertEqual((calls[0][1]["x"], calls[0][1]["y"]),
                         (-1920, -200))

    def test_capture_frame_rect_from_geometry_record(self):
        from core.desktop import control_system as cs

        info = {"cropped": False, "screen_width": 3840,
                "screen_height": 1280,
                "virtual_bounds": (-1920, -200, 1919, 1079)}
        fake_manager = types.SimpleNamespace(
            capture_screen=lambda **_kw: (b"jpeg", "image/jpeg"),
            last_capture_info=lambda: dict(info))
        with mock.patch.dict(
                sys.modules,
                {"core.desktop.vision": types.SimpleNamespace(
                    vision_manager=fake_manager)}):
            data, _mime, rect = cs._capture_screen_frame(
                include_cursor=True, full_screen=True)
        self.assertEqual(data, b"jpeg")
        self.assertEqual(rect, (-1920, -200, 3840, 1280))


class OrbSummonTests(unittest.TestCase):
    def test_orb_fraction_mirrored_displays_not_double_counted(self):
        import gui.mini_orb as orb

        rects = [(0, 0, 1920, 1080), (0, 0, 1920, 1080)]
        self.assertEqual(orb.orb_visible_fraction((0, 0), rects), 1.0)
        self.assertEqual(
            orb.orb_visible_fraction((-46, 0), rects), 0.5)
        overlap = [(0, 0, 92, 46), (0, 23, 92, 46)]
        self.assertAlmostEqual(
            orb.orb_visible_fraction((0, 0), overlap), 0.75)

    def test_summon_malformed_screens_and_cursor(self):
        from gui.summon_window import summon_geometry

        good = {"geometry": (-1920, -200, 1920, 1080),
                "work_area": (-1920, -200, 1920, 1040)}
        result = summon_geometry(
            (math.nan, 0),
            [{"geometry": (0, 0, -5, 1080),
              "work_area": (0, 0, 1920, 1040)}, good])
        self.assertIsNotNone(result["rect"])
        x, y, w, h = result["rect"]
        self.assertTrue(-1920 <= x and x + w <= 0)
        self.assertTrue(-200 <= y and y + h <= 840)
        result = summon_geometry(
            (0, 0), [{"geometry": (0, 0, 1920, 1080),
                      "work_area": (0, 0, -1, -1)}])
        self.assertIsNone(result["rect"])
        result = summon_geometry((0, 0), [good], width=0)
        self.assertIsNone(result["rect"])
        self.assertEqual(result["reason"], "invalid-size")


class VisionCropTests(unittest.TestCase):
    def test_partial_outside_monitor_crop_refused(self):
        from PIL import Image

        from core.desktop import vision_manager as vm

        manager = vm.VisionManager.__new__(vm.VisionManager)
        manager._last_marks = []
        manager._capture_counter = 0
        manager._last_capture_info = None
        manager._last_sent_frame = None
        image = Image.new("RGB", (3840, 1280))
        meta = {"screen_width": 3840, "screen_height": 1280,
                "image_width": 3840, "image_height": 1280,
                "cropped": False, "crop_left": 0, "crop_top": 0,
                "crop_width": 3840, "crop_height": 1280}
        with mock.patch.object(
                manager, "capture_native_image",
                return_value=(image, dict(meta))), \
                mock.patch.object(
                    vm, "_virtual_screen_bounds",
                    return_value=(-1920, -200, 1920, 1080)):
            with self.assertRaises(ValueError):
                manager.capture_screen(
                    full_screen=True,
                    crop_rect=(-2000, -200, 0, 880))
            data, _mime = manager.capture_screen(
                full_screen=True,
                crop_rect=(-1920, -200, 0, 880))
        self.assertTrue(data)
        info = manager.last_capture_info()
        self.assertEqual(
            (info["crop_left"], info["crop_top"],
             info["crop_width"], info["crop_height"]),
            (-1920, -200, 1920, 1080))


if __name__ == "__main__":
    unittest.main()
