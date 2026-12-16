from __future__ import annotations

import json
import os
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QAbstractButton, QLabel
    _QT = True
except Exception:
    _QT = False

from tests.test_chat_ui import WindowBase, _QT as _CHAT_QT


def _valid_pack():
    return {
        "schema_version": 1,
        "name": "Probe",
        "tokens": {
            "surface": "#101418",
            "surface_variant": "#1B222B",
            "on_surface": "#F2F5F8",
            "on_surface_variant": "#D7DEE8",
            "primary": "#35D6FF",
            "on_primary": "#04121A",
            "accent": "#35D6FF",
            "on_accent": "#04121A",
            "error": "#C81E1E",
            "on_error": "#FFFFFF",
            "radius": 12,
            "spacing": 8,
        },
    }


class ResolveContrastTests(unittest.TestCase):
    def test_every_theme_every_mode_reads(self):
        from gui.style import THEMES
        from gui.theme import CONTRAST_FLOOR, contrast_ratio, resolve_theme
        self.assertEqual(len(THEMES), 12)
        for name in THEMES:
            for mode in ("Dark", "Light"):
                theme = resolve_theme(name, mode=mode)
                for pair, ratio in theme.contrast_report().items():
                    self.assertGreaterEqual(
                        ratio, CONTRAST_FLOOR, (name, mode, pair, ratio))
                for field in ("accent_hex", "accent_2", "highlight"):
                    ratio = contrast_ratio(getattr(theme, field), theme.bg)
                    self.assertGreaterEqual(
                        ratio, CONTRAST_FLOOR, (name, mode, field, ratio))

    def test_custom_accent_reads_in_both_modes(self):
        from gui.theme import CONTRAST_FLOOR, contrast_ratio, resolve_theme
        for hexv in ("#000000", "#FFFFFF", "#123456", "#35D6FF"):
            for mode in ("Dark", "Light"):
                theme = resolve_theme(
                    {"accent": hexv, "accent_2": hexv}, mode=mode)
                self.assertGreaterEqual(
                    contrast_ratio(theme.accent_hex, theme.bg),
                    CONTRAST_FLOOR, (hexv, mode, theme.accent_hex))
                self.assertGreaterEqual(
                    contrast_ratio(theme.highlight, theme.bg),
                    CONTRAST_FLOOR, (hexv, mode, theme.highlight))

    def test_light_mode_surfaces_are_light(self):
        from gui.theme import resolve_theme
        theme = resolve_theme("Cyan", mode="Light")
        self.assertEqual(theme.surface_1, "#FFFFFF")
        self.assertNotEqual(theme.surface_2, theme.surface_l1)


class PackValidationTests(unittest.TestCase):
    def test_valid_pack_passes(self):
        from core import theme_packs
        self.assertEqual(theme_packs.validate_pack(_valid_pack()), [])
        pack = theme_packs.load_pack(json.dumps(_valid_pack()))
        self.assertEqual(pack["name"], "Probe")

    def test_unreadable_pairs_rejected(self):
        from core import theme_packs
        pack = _valid_pack()
        pack["tokens"].update({
            "surface": "#FFFFFF",
            "on_surface": "#111111",
            "surface_variant": "#FFFFFF",
            "on_surface_variant": "#FFFFFF",
            "primary": "#FFFFFF",
            "on_primary": "#FFFFFF",
            "accent": "#000000",
            "on_accent": "#000000",
            "error": "#FFFFFF",
            "on_error": "#FFFFFF",
        })
        paths = {item.path for item in theme_packs.validate_pack(pack)}
        self.assertTrue({
            "tokens.on_surface_variant", "tokens.on_primary",
            "tokens.on_accent", "tokens.on_error",
            "tokens.primary",
        }.issubset(paths), paths)

    def test_hostile_pack_shapes_rejected(self):
        from core import theme_packs
        cases = []
        pack = _valid_pack()
        pack["schema_version"] = True
        cases.append(pack)
        pack = _valid_pack()
        pack["schema_version"] = 1.0
        cases.append(pack)
        pack = _valid_pack()
        pack["name"] = "x" * 100000
        cases.append(pack)
        pack = _valid_pack()
        pack["name"] = "bad\nname\u202e"
        cases.append(pack)
        pack = _valid_pack()
        pack["surprise"] = {"nested": True}
        cases.append(pack)
        pack = _valid_pack()
        pack["tokens"]["radius"] = 1e308
        cases.append(pack)
        pack = _valid_pack()
        pack["tokens"]["spacing"] = float("nan")
        cases.append(pack)
        pack = _valid_pack()
        del pack["tokens"]["accent"]
        cases.append(pack)
        for case in cases:
            self.assertTrue(theme_packs.validate_pack(case), case)

    def test_hostile_pack_text_rejected(self):
        from core import theme_packs
        texts = [
            '{"schema_version":1,"schema_version":1,"name":"x","tokens":{}}',
            '{"schema_version":1,"name":"x","tokens":{"radius":NaN}}',
            '{"schema_version":1,"name":"x","tokens":{"radius":Infinity}}',
            "x" * 70000,
            "[" * 5000 + "]" * 5000,
            None,
            42,
        ]
        for text in texts:
            with self.assertRaises(theme_packs.ThemePackError, msg=repr(text)[:60]):
                theme_packs.load_pack(text)

    def test_seed_validation_and_sweep(self):
        from core import theme_packs
        for seed in (
                theme_packs.HctSeed(float("nan"), 0.5, 50),
                theme_packs.HctSeed(120, float("inf"), 50),
                theme_packs.HctSeed(720, 0.5, 50),
                theme_packs.HctSeed(120, 5, 50),
                theme_packs.HctSeed(120, 0.5, 150),
                theme_packs.HctSeed(-1, 0.5, 50),
                theme_packs.HctSeed(True, 0.5, 50),
                "not-a-seed"):
            with self.assertRaises(ValueError, msg=repr(seed)):
                theme_packs.seed_tokens_from_hct(seed)
        with self.assertRaises(ValueError):
            theme_packs.seed_tokens_from_rgb(True, 0, 0)
        for hue in range(0, 361, 5):
            for saturation in (0, 0.5, 1):
                tokens = theme_packs.seed_tokens_from_hct(
                    theme_packs.HctSeed(hue, saturation, 50))
                failures = theme_packs.validate_pack(
                    {"schema_version": 1, "name": "Seed", "tokens": tokens})
                self.assertEqual(failures, [], (hue, saturation))

    def test_pack_accent_gate_is_truthful(self):
        from core.tokens_gate import gate_custom_accent
        from core.w9_wiring_chat import apply_theme_pack_text
        pack = _valid_pack()
        pack["tokens"].update({
            "surface": "#FFFFFF", "surface_variant": "#EDF1F7",
            "on_surface": "#111111", "on_surface_variant": "#222222",
            "primary": "#123456", "on_primary": "#FFFFFF",
        })
        pack["tokens"]["accent"] = "#123456"
        pack["tokens"]["on_accent"] = "#FFFFFF"
        stored = {}

        class Settings:
            def setValue(self, key, value):
                stored[key] = value

            def sync(self):
                pass

            def value(self, key, default=None):
                return stored.get(key, default)

            def status(self):
                return 0

            def fileName(self):
                return ""

        result = apply_theme_pack_text(json.dumps(pack), Settings())
        self.assertEqual(result["requested_accent"], "#123456")
        self.assertEqual(result["accent"], gate_custom_accent("#123456"))
        self.assertEqual(
            stored["appearance/custom_hex"], result["accent"])


class FontScaleAndThemeDictTests(unittest.TestCase):
    def test_font_scale_extremes_build(self):
        from gui.style import build_stylesheet
        from gui.theme import resolve_theme
        for scale in (0.8, 1.0, 2.0):
            self.assertTrue(build_stylesheet("Cyan", font_scale=scale))
            self.assertEqual(
                resolve_theme("Cyan", font_scale=scale).font_scale, scale)

    def test_hostile_font_scale_rejected_plainly(self):
        from gui.style import build_stylesheet
        from gui.theme import resolve_theme
        for scale in (float("nan"), float("inf"), 0, -1, 100, "big", True):
            with self.assertRaises(ValueError, msg=repr(scale)):
                build_stylesheet("Cyan", font_scale=scale)
            with self.assertRaises(ValueError, msg=repr(scale)):
                resolve_theme("Cyan", font_scale=scale)

    def test_hostile_theme_dict_rejected(self):
        from gui.style import build_stylesheet
        cases = [
            {"accent": "#35D6FF", "accent_2": "#35D6FF",
             "focus_border": "x} * { color: red"},
            {"accent": "red", "accent_2": "#35D6FF"},
            {"accent": "#35D6FF", "accent_2": "#35D6FF",
             "evil": "#000000"},
            {"accent": "#35D6FF"},
            {"accent": "#35D6FF", "accent_2": "#35D6FF",
             "name": "x" * 100},
        ]
        for case in cases:
            with self.assertRaises(ValueError, msg=repr(case)):
                build_stylesheet(case)


@unittest.skipUnless(_QT and _CHAT_QT, "Qt unavailable")
class ThemeWindowTests(WindowBase):
    @classmethod
    def setUpClass(cls):
        cls._base = WindowBase()
        cls._base.setUp()
        cls.window = cls._base.window
        cls.app = cls._base.app

    @classmethod
    def tearDownClass(cls):
        cls._base.tearDown()

    def setUp(self):
        self.window = type(self).window
        self.app = type(self).app
        self._window = self.window

    def tearDown(self):
        pass

    def _apply_theme(self, name):
        self.window.settings.setValue("theme", name)
        self.window._apply_appearance()
        self.app.processEvents()

    def test_every_theme_every_page_renders_text(self):
        from gui.style import TEXT, TEXT_MUTED, THEMES
        window = self.window
        window.resize(1280, 720)
        window.show()
        self.app.processEvents()
        self.assertEqual(window.pages.count(), 15)
        for name in THEMES:
            self._apply_theme(name)
            for index in range(window.pages.count()):
                window._show_page(index)
                self.app.processEvents()
                page = window.pages.currentWidget()
                labels = [
                    item for item in page.findChildren(QLabel)
                    if item.isVisible() and item.text().strip()]
                self.assertTrue(labels, (name, index))
                image = page.grab().toImage()
                self.assertFalse(image.isNull(), (name, index))
                colours = set()
                step_x = max(1, image.width() // 40)
                step_y = max(1, image.height() // 25)
                for y in range(0, image.height(), step_y):
                    for x in range(0, image.width(), step_x):
                        colours.add(image.pixelColor(x, y).rgb())
                self.assertGreater(len(colours), 3, (name, index))
                if name == "Light":
                    for widget in page.findChildren(QLabel) + page.findChildren(QAbstractButton):
                        sheet = widget.styleSheet()
                        self.assertNotIn(TEXT, sheet, (index, widget.text() if hasattr(widget, "text") else ""))
                        self.assertNotIn(TEXT_MUTED, sheet, (index, widget.text() if hasattr(widget, "text") else ""))

    def test_font_scale_extremes_keep_pages_usable(self):
        from gui.style import build_stylesheet
        window = self.window
        window.resize(1280, 720)
        window.show()
        for scale in (0.8, 2.0):
            window.setStyleSheet(build_stylesheet("Cyan", font_scale=scale))
            self.app.processEvents()
            for index in range(window.pages.count()):
                window._show_page(index)
                self.app.processEvents()
                page = window.pages.currentWidget()
                labels = [
                    item for item in page.findChildren(QLabel)
                    if item.isVisible() and item.text().strip()]
                self.assertTrue(labels, (scale, index))
                self.assertFalse(page.grab().isNull(), (scale, index))
                rects = []
                for button in page.findChildren(QAbstractButton):
                    if not button.isVisible() or button.width() <= 0:
                        continue
                    top_left = button.mapTo(window, button.rect().topLeft())
                    rect = (top_left.x(), top_left.y(),
                            button.width(), button.height())
                    if rect[0] + rect[2] <= 0 or rect[1] + rect[3] <= 0:
                        continue
                    if rect[0] >= window.width() or rect[1] >= window.height():
                        continue
                    rects.append((button, rect))
                for first in range(len(rects)):
                    for second in range(first + 1, len(rects)):
                        left, a = rects[first]
                        right, b = rects[second]
                        if left.isAncestorOf(right) or right.isAncestorOf(left):
                            continue
                        overlap_x = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
                        overlap_y = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
                        self.assertLessEqual(
                            overlap_x * overlap_y,
                            0.25 * min(a[2] * a[3], b[2] * b[3]),
                            (scale, index, a, b))
        self._apply_theme("Cyan")

    def test_reduced_motion_honoured(self):
        from gui import room_home
        window = self.window
        window.settings.setValue("motion/level", "off")
        window.settings.setValue("motion/reduced", True)
        self.assertFalse(window._animate_enabled())
        self.assertTrue(window._motion_reduced())
        window.show_toast("Motion probe")
        self.app.processEvents()
        toast = window._active_toast
        self.assertIsNone(getattr(toast, "_animation", None))
        toast.hide()
        hero = getattr(window, "_home_hero", None)
        if hero is not None:
            room_home.BOOT_PLAYED = False
            window._home_boot()
            self.assertIsNone(getattr(hero, "boot_animation", None))
        window.settings.setValue("motion/level", "full")
        window.settings.setValue("motion/reduced", False)

    def test_theme_switch_mid_dialog(self):
        from voice_assistant.gui.design_system.dialogs import HudDialog
        from gui.style import THEMES, _resolve_theme
        window = self.window
        self._apply_theme("Light")
        dialog = HudDialog(window, title="Probe")
        dialog.add_title("Probe")
        dialog.add_body("Body")
        dialog.show()
        self.app.processEvents()
        light = _resolve_theme(THEMES["Light"])
        self.assertIn(light["text"].lower(), dialog.styleSheet().lower())
        self._apply_theme("Cyan")
        self.app.processEvents()
        cyan = _resolve_theme(THEMES["Cyan"])
        self.assertIn(cyan["text"].lower(), dialog.styleSheet().lower())
        self.assertNotIn(light["text"].lower(), dialog.styleSheet().lower())
        dialog.close()
        dialog.deleteLater()
        self._apply_theme("Cyan")


if __name__ == "__main__":
    unittest.main()
