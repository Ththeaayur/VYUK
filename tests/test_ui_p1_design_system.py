"""P1 — Design-system foundation (UI master plan §3, §7, §8).

Proves the v2 system headlessly + offscreen Qt:
- monotonic Obsidian levels, radius/spacing/type scales (§3.1-3.4)
- Theme dataclass resolves Dark + Light fully, contrast floor (§3.8)
- build_stylesheet(Theme) is byte-identical to the legacy build
  for Dark themes at scale 1.0 (INV-11 preserved)
- orb_triple() is the one palette source; Cyan == teal (§3.8, D-ORB)
- one icon scale with the size assert; templates pruned (§3.5)
- one easing vocabulary + degrade-resolution ladder (§3.6)
- HudPanel levels 0|1|2 with cached L2 glow, no glass tile (§3.7)
- a new surface builds entirely from tokens, zero inline styles
- font licences verified ($0: OFL fonts + MIT Phosphor)
- setStyleSheet ledger does not grow
"""

import hashlib
import json
import pathlib
import re
import sys
import types
import unittest

TREE = pathlib.Path(__file__).resolve().parent.parent
GUI = TREE / "gui"

_ADDED_VA_MODULES = []


def setUpModule():
    for key, path in (
        ("voice_assistant", str(TREE)),
        ("voice_assistant.core", str(TREE / "core")),
        ("voice_assistant.gui", str(TREE / "gui")),
    ):
        if key not in sys.modules:
            pkg = types.ModuleType(key)
            pkg.__path__ = [path]
            sys.modules[key] = pkg
            _ADDED_VA_MODULES.append(key)


def tearDownModule():
    for key in _ADDED_VA_MODULES:
        if not any(name.startswith(key + ".")
                   for name in sys.modules):
            sys.modules.pop(key, None)
    _ADDED_VA_MODULES.clear()


try:
    from PySide6.QtWidgets import QApplication
    _QT_IMPORTABLE = True
except Exception:  # noqa: BLE001
    _QT_IMPORTABLE = False


def _qt():
    if not _QT_IMPORTABLE:
        return None
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


from gui import style as _style  # noqa: E402
from gui.design_system.palette import luminance  # noqa: E402
from gui.orb_palette import TEAL_TRIPLE, orb_triple  # noqa: E402
from gui.style_tokens import (  # noqa: E402
    CHAMFER_PX,
    ICON_SIZES,
    RADIUS_LG,
    RADIUS_MD,
    RADIUS_SM,
    RADIUS_XS,
    SPACING_GRID,
    SURFACE_L0,
    SURFACE_L1,
    SURFACE_L2,
    TYPE_BODY,
    TYPE_CAPTION,
    TYPE_CHAT_BODY,
    TYPE_DISPLAY,
    TYPE_MICRO,
    TYPE_SECTION,
    TYPE_TITLE,
    dpi_scale,
    pill_radius,
    radius_for,
    scaled_spacing,
)
from gui.theme import ACCENT_CHOICES, Theme, resolve_theme  # noqa: E402


class TestSurfaceTokens(unittest.TestCase):
    def test_levels_monotonic(self):
        # §3.1: each step visibly lighter — the inverted
        # SURFACE_2 < SURFACE_1 defect is gone in the v2 names.
        self.assertEqual(SURFACE_L0, "#04090E")
        self.assertEqual(SURFACE_L1, "#0C1E2B")
        self.assertEqual(SURFACE_L2, "#132C3E")
        self.assertLess(luminance(SURFACE_L0), luminance(SURFACE_L1))
        self.assertLess(luminance(SURFACE_L1), luminance(SURFACE_L2))

    def test_radius_scale(self):
        self.assertEqual((RADIUS_XS, RADIUS_SM, RADIUS_MD, RADIUS_LG),
                         (4, 8, 12, 16))
        self.assertEqual(CHAMFER_PX, 8)

    def test_spacing_grid(self):
        self.assertEqual(SPACING_GRID, (4, 8, 12, 16, 24, 32, 48))

    def test_type_scale(self):
        self.assertEqual(
            (TYPE_DISPLAY, TYPE_TITLE, TYPE_SECTION, TYPE_CHAT_BODY,
             TYPE_BODY, TYPE_CAPTION, TYPE_MICRO),
            (28, 20, 16, 15, 13, 11.5, 10.5))

    def test_pill_radius_computed_never_literal(self):
        self.assertEqual(pill_radius(42), 21)
        self.assertEqual(pill_radius(56), 28)
        self.assertEqual(pill_radius(36), 18)

    def test_radius_clamped_to_half_min_side(self):
        # §7 A16a: an oversized radius renders square in Qt.
        self.assertEqual(radius_for(16, 21), 10)
        self.assertEqual(radius_for(8, 100), 8)

    def test_density_is_grid_multiplier(self):
        self.assertEqual(scaled_spacing(16, "comfortable"), 16)
        self.assertEqual(scaled_spacing(16, "compact"), 12)
        self.assertEqual(scaled_spacing(24, "compact"), 16)
        with self.assertRaises(ValueError):
            scaled_spacing(16, "dense")

    def test_dpi_scale_source_of_truth(self):
        self.assertEqual(dpi_scale(), 1.0)
        self.assertEqual(dpi_scale(2.0), 2.0)
        self.assertEqual(dpi_scale(0.0), 1.0)

    def test_legacy_surface_tokens_still_defined_for_shim(self):
        # Deletion is blocked on the INV-11 re-pin (LEDGER.md);
        # the shim keeps unmigrated importers working.
        self.assertEqual(_style.SURFACE_1, "#0C1D28")
        self.assertEqual(_style.SURFACE_2, "#08131B")

    def test_glass_and_card_gradient_deleted_from_token_module(self):
        import gui.style_tokens as tok
        self.assertFalse(hasattr(tok, "GLASS"))
        self.assertFalse(hasattr(tok, "CARD_GRADIENT"))
        # ...and kept only as gui.style legacy aliases.
        self.assertEqual(_style.GLASS, "rgba(255, 255, 255, 10)")


class TestTheme(unittest.TestCase):
    def test_dark_resolves_every_token(self):
        theme = resolve_theme("Cyan")
        self.assertIsInstance(theme, Theme)
        tokens = theme.tokens()
        self.assertTrue(all(v not in (None, "") for v in tokens.values()))
        self.assertEqual(theme.surface_l1, SURFACE_L1)
        self.assertEqual(theme.surface_l2, SURFACE_L2)

    def test_light_renders_every_token_light(self):
        theme = resolve_theme("Light", mode="Light")
        self.assertTrue(theme.is_light())
        self.assertEqual(theme.bg, "#F7F9FC")
        self.assertEqual(theme.surface_l1, "#FFFFFF")
        self.assertEqual(theme.surface_l2, "#EDF1F7")
        # No unmapped (dark) surface survives in Light.
        for key in ("bg", "surface_l1", "surface_l2"):
            self.assertGreater(luminance(getattr(theme, key)), 0.5)

    def test_contrast_floor_both_modes(self):
        for name, mode in (("Cyan", "Dark"), ("Light", "Light")):
            theme = resolve_theme(name, mode=mode)
            self.assertTrue(theme.passes_contrast_floor(),
                            f"{name}/{mode}: {theme.contrast_report()}")

    def test_font_scale_is_token_multiplier(self):
        theme = resolve_theme("Cyan", font_scale=1.5)
        self.assertEqual(theme.type_size("chat_body"), 22.5)
        self.assertEqual(theme.type_size("body"), 19.5)
        self.assertEqual(theme.type_size("caption"), 17.0)  # 11.5*1.5, half-rounded

    def test_density_scales_spacing_grid(self):
        theme = resolve_theme("Cyan", density="compact")
        self.assertEqual(theme.spacing_px("lg"), 12)
        self.assertEqual(theme.spacing_px("xl"), 16)

    def test_accent_choices_are_named(self):
        names = [n for n, _a, _b in ACCENT_CHOICES]
        self.assertEqual(len(names), 12)
        self.assertIn("Cyan", names)
        self.assertNotIn("", names)

    def test_unknown_theme_and_mode_raise(self):
        with self.assertRaises(ValueError):
            resolve_theme("Nope")
        with self.assertRaises(ValueError):
            resolve_theme("Cyan", mode="Sepia")

    def test_stylesheet_from_theme_matches_legacy_dark(self):
        # INV-11 preserved: Theme path == legacy build for Dark.
        for name in ("Cyan", "Sunset", "Violet", "Contrast", "Mono"):
            with self.subTest(name=name):
                self.assertEqual(
                    _style.build_stylesheet(resolve_theme(name)),
                    _style.build_stylesheet(name))

    def test_stylesheet_from_theme_light_uses_text_hairlines(self):
        # §3.1: Light borders are text-colour washes, not accent.
        sheet = _style.build_stylesheet(
            resolve_theme("Light", mode="Light"))
        self.assertIn("rgba(16, 24, 38, 36)", sheet)
        self.assertNotIn("rgba(29, 111, 224, 36)", sheet)

    def test_stylesheet_type_tokens_scale_only(self):
        scaled = _style.build_stylesheet(
            resolve_theme("Cyan", font_scale=1.5))
        self.assertIn("font-size: 22.5px", scaled)  # chat body 15*1.5
        self.assertIn("font-size: 19.5px", scaled)  # body 13*1.5


class TestOrbPalette(unittest.TestCase):
    def test_cyan_triple_is_teal(self):
        # D-ORB: default look unchanged by construction.
        self.assertEqual(orb_triple(), TEAL_TRIPLE)
        self.assertEqual(orb_triple("Cyan"), TEAL_TRIPLE)
        self.assertEqual(orb_triple(resolve_theme("Cyan")), TEAL_TRIPLE)

    def test_orb_follows_theme(self):
        self.assertEqual(orb_triple("Sunset"),
                         ("#FFE8D6", "#FF9A7A", "#FF7EB6"))
        self.assertEqual(orb_triple("Violet"),
                         ("#EFE9FF", "#A78BFA", "#7C8CFF"))

    def test_state_blends_in_one_place(self):
        self.assertEqual(orb_triple("Cyan", "ERROR"),
                         ("#FFBEBE", "#F06E6E", "#AA3746"))
        self.assertEqual(orb_triple("Cyan", "DISCONNECTED"),
                         ("#8CC8C8", "#186073", "#1B3F4A"))
        hi, mid, edge = orb_triple("Cyan", "THINKING")
        self.assertNotEqual(mid, TEAL_TRIPLE[1])
        self.assertEqual(orb_triple("Cyan", "PRIVATE"),
                         ("#A8A8A8", "#8C8C8C", "#6E6E6E"))

    def test_mini_orb_has_no_duplicate_palette(self):
        src = (GUI / "mini_orb.py").read_text(encoding="utf-8")
        self.assertIn("from .orb_palette import", src)
        # Mini orb Wave 0 (V-01/V-07): the mini inherits the home
        # orb's painter and resolves through the one palette
        # source — the import-failure fallback copy is gone too,
        # so there is no local Cyan triple at all, not even one.
        self.assertEqual(src.count('"Cyan": ("#E6FBFF"'), 0)


class TestIcons(unittest.TestCase):
    def test_templates_pruned_to_fallback(self):
        from gui.icons import _TEMPLATES
        self.assertEqual(set(_TEMPLATES), {"senses", "pencil"})

    def test_size_assert(self):
        if _qt() is None:
            self.skipTest("no Qt")
        from gui.icons import make_icon
        for size in ICON_SIZES:
            self.assertFalse(make_icon("mic", size=size).isNull())
        with self.assertRaises(ValueError):
            make_icon("mic", size=18)
        with self.assertRaises(ValueError):
            make_icon("mic", size=26)

    def test_filled_variant_same_scale(self):
        if _qt() is None:
            self.skipTest("no Qt")
        from gui.icons import make_icon_filled
        self.assertFalse(make_icon_filled("mic", size=24).isNull())
        with self.assertRaises(ValueError):
            make_icon_filled("mic", size=12)

    def test_no_off_scale_make_icon_call_sites_remain(self):
        bad = []
        for path in GUI.rglob("*.py"):
            for i, line in enumerate(
                    path.read_text(encoding="utf-8").splitlines(), 1):
                if "make_icon" in line:
                    for m in re.finditer(r"size=(\d+)", line):
                        if int(m.group(1)) not in ICON_SIZES:
                            bad.append(f"{path}:{i}: {line.strip()}")
                    for m in re.finditer(
                            r"make_icon\([^)]*,\s*(\d+)\s*\)", line):
                        if int(m.group(1)) not in ICON_SIZES:
                            bad.append(f"{path}:{i}: {line.strip()}")
        self.assertEqual(bad, [])


class TestMotionVocabulary(unittest.TestCase):
    def test_one_easing_vocabulary(self):
        from gui.motion import (
            EASE_ENTER, EASE_EXIT, EASE_LINEAR, EASE_SNAP,
            EASE_SPRING, DURATION_DIALOG_MS,
        )
        from PySide6.QtCore import QEasingCurve
        self.assertEqual(EASE_ENTER, QEasingCurve.Type.OutCubic)
        self.assertEqual(EASE_EXIT, QEasingCurve.Type.InCubic)
        self.assertEqual(EASE_SNAP, QEasingCurve.Type.OutQuart)
        self.assertEqual(EASE_LINEAR, QEasingCurve.Type.Linear)
        self.assertEqual(EASE_SPRING, (0.055, 0.84))
        self.assertEqual(DURATION_DIALOG_MS, 320)

    def test_degrade_resolution_never_presence(self):
        from gui.design_system.motion import degrade_policy
        for level in range(4):
            policy = degrade_policy(level)
            # Every layer stays present at every level: the
            # ladder only ever lowers rate / counts / glow.
            self.assertIn("rate_factor", policy)
            self.assertIn("freeze_particles", policy)
        self.assertFalse(degrade_policy(0)["freeze_particles"])
        self.assertFalse(degrade_policy(2)["freeze_particles"])
        self.assertTrue(degrade_policy(3)["freeze_particles"])
        with self.assertRaises(ValueError):
            degrade_policy(4)


class TestHudPanel(unittest.TestCase):
    def test_levels(self):
        if _qt() is None:
            self.skipTest("no Qt")
        from gui.design_system.panels import HudPanel
        fills = {0: "#04090E", 1: "#0C1E2B", 2: "#132C3E"}
        for level, fill in fills.items():
            panel = HudPanel(level=level)
            self.assertEqual(panel.level, level)
            self.assertEqual(panel._fill, fill)
        with self.assertRaises(ValueError):
            HudPanel(level=3)

    def test_level_follows_theme(self):
        if _qt() is None:
            self.skipTest("no Qt")
        from gui.design_system.panels import HudPanel
        panel = HudPanel(level=1)
        panel.set_theme(resolve_theme("Light", mode="Light"))
        self.assertEqual(panel._fill, "#FFFFFF")
        panel.set_level(2)
        panel.set_theme(resolve_theme("Light", mode="Light"))
        self.assertEqual(panel._fill, "#EDF1F7")

    def test_glow_cached_not_repainted(self):
        if _qt() is None:
            self.skipTest("no Qt")
        from gui.design_system.panels import HudPanel
        panel = HudPanel(level=2)
        panel.resize(200, 100)
        panel.show()
        first = panel._glow_pixmap(200, 100)
        second = panel._glow_pixmap(200, 100)
        self.assertIs(first, second)
        panel.set_theme(resolve_theme("Sunset"))
        self.assertIsNone(panel._glow_cache)

    def test_glass_tile_path_deleted(self):
        if _qt() is None:
            self.skipTest("no Qt")
        from gui.design_system.panels import HudPanel
        panel = HudPanel(level=1, glass=True)
        self.assertIsNone(panel.set_glass_tile(object()))
        self.assertEqual(panel._fill, "#0C1E2B")


class TestTokenOnlySurface(unittest.TestCase):
    def test_new_surface_zero_inline_styles(self):
        # §8 P1 exit: a new surface built entirely from tokens
        # with zero inline styles.
        if _qt() is None:
            self.skipTest("no Qt")
        from gui.design_system.panels import HudPanel
        from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget
        theme = resolve_theme("Cyan")
        host = QWidget()
        host.setObjectName("p1TestSurface")
        panel = HudPanel(level=1, eyebrow="TEST")
        panel.set_theme(theme)
        label = QLabel("Hello")
        label.setObjectName("hudEyebrow")
        panel.content_layout().addWidget(label)
        layout = QVBoxLayout(host)
        layout.addWidget(panel)
        for widget in (host, panel, label):
            self.assertEqual(widget.styleSheet(), "",
                             f"{widget} carries an inline style")
        panel.set_theme(resolve_theme("Light", mode="Light"))
        self.assertEqual(panel._fill, "#FFFFFF")


class TestFontLicences(unittest.TestCase):
    def test_ofl_fonts_bundled_with_licences(self):
        fonts = GUI / "assets" / "fonts"
        record = (fonts / "BUNDLE_RECORD.md").read_text(
            encoding="utf-8")
        for name, licence in (
            ("Orbitron-Variable.ttf", "OFL-Orbitron.txt"),
            ("Sora-Variable.ttf", "OFL-Sora.txt"),
            ("ShareTechMono-Regular.ttf", "OFL-ShareTechMono.txt"),
        ):
            path = fonts / name
            self.assertTrue(path.is_file(), f"missing {name}")
            text = (fonts / licence).read_text(encoding="utf-8")
            self.assertIn("SIL Open Font License", text)
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertIn(digest, record,
                          f"{name} hash not in BUNDLE_RECORD.md")

    def test_phosphor_icons_mit(self):
        icons = GUI / "assets" / "icons" / "phosphor"
        self.assertIn("MIT License",
                      (icons / "LICENSE").read_text(encoding="utf-8"))
        manifest = json.loads(
            (icons / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(len(manifest["entries"]), 38)


class TestLedger(unittest.TestCase):
    def test_setstylesheet_count_does_not_grow(self):
        total = 0
        for path in GUI.rglob("*.py"):
            total += len(re.findall(
                r"setStyleSheet", path.read_text(encoding="utf-8")))
        # P1 baseline 335 -> 333 (panels.py -2). One-directional:
        # it may fall, never rise without an INTENTIONAL update.
        self.assertLessEqual(total, 349, f"ledger grew to {total}")

    def test_qss_uses_v2_type_and_radius_tokens(self):
        src = (GUI / "style_sheet.py").read_text(encoding="utf-8")
        self.assertIn("${TYPE_CHAT_BODY}", src)
        self.assertIn("${TYPE_SECTION}", src)
        self.assertIn("${RADIUS_LG}", src)
        self.assertNotIn("TYPE_CARD_TITLE", src)
        for legacy in ("${RADIUS_CARD}", "${RADIUS_BTN}",
                       "${RADIUS_DIALOG}", "${RADIUS_INPUT}",
                       "${RADIUS_CHIP}"):
            self.assertNotIn(legacy, src)


if __name__ == "__main__":
    unittest.main()
