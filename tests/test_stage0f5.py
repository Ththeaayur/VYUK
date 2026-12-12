"""Stage 0 features batch 5 (Group B look-and-sound, 2026-11-22):
items 9 (light theme — was MISSING), 10 (narrow window below
908 px — was MISSING), 11 (verbosity control — was MISSING),
12 (larger-text mode — was PARTIAL: the audit's "dead key" claim
is WRONG, appearance_font_scale was live; the real gaps were the
choices stopping at 120% and custom-painted text not scaling),
13 (high-contrast — already DONE, pinned here as still holding).

This suite pins the batch so it can never regress silently:

- Light is the 12th theme (was 11), with the contrast-verified
  palette (text 16.86, muted 7.14, faint 5.14 on bg); the
  stylesheet builds for Light and carries the setup-banner rules;
  the banner, kicker, HudPanel, Activity pane, Pulse rows,
  Overview backdrops, Senses text and Views panels all take the
  resolved Light theme (the first-pass renders showed every one
  of them leaking house-dark chrome).
- The compact tier (< 908): WINDOW_MINIMUM (640, 500); the shell
  minimum 64 + 56 + 240 + 12 + 240 = 612 <= 640; the chat floor
  is tiered (240 compact, 300 elsewhere) and _apply_breakpoint_tier
  wires it onto the panel — the pure-logic module always said so,
  but the panel kept its build-time 300 px hard minimum, so the
  shell minimum was 672 and the content overflowed the 640 window
  by 32 px (P21 root cause, found by the probe). The visualizer
  relaxes to the tier hero floor; the Remembered-approvals row
  wraps (FlowLayout); the Contacts empty state wraps.
- Verbosity: reply_verbosity (balanced default, env
  VYUK_REPLY_VERBOSITY) — ConfigSpec 112 fields / 107 env-backed;
  concise/detailed carry a directive, balanced carries none;
  concise caps at 256 output tokens.
- Larger text: choices run to 150% (1.0 / 1.15 / 1.3 / 1.5) and
  the stylesheet scales (13 px -> 19.5 px at 1.5); the painted
  widgets carry set_font_scale.
- Census UNMOVED (no new tools): 769 / 384 read / 385 effectful /
  169 confirm / params 2121 / grouped 766 / closed 768 /
  already-verified 319 / §2c 385 / labels 694 / desktop offered 76.

Stdlib unittest only. The theme/breakpoint/verbosity/census legs
are pure logic + AST pins and run on both interpreters; the
splitter/wrap legs are offscreen Qt mechanism tests (real
QSplitter / QListWidget geometry, not the full window) and skip
where PySide6 is absent. The real-window proof lives in the
repro probe (32/32) and the by-eye renders in stage0f5_work/.
"""
try:
    from _census import CLOSED_SCHEMA_COUNT, CONFIRM_COUNT, DESKTOP_OFFERED_COUNT, EFFECTFUL_COUNT, GROUPED_COUNT, PARAM_COUNT, READ_COUNT, TOOL_COUNT
except ImportError:
    from tests._census import CLOSED_SCHEMA_COUNT, CONFIRM_COUNT, DESKTOP_OFFERED_COUNT, EFFECTFUL_COUNT, GROUPED_COUNT, PARAM_COUNT, READ_COUNT, TOOL_COUNT

import ast
import dataclasses
import importlib.util
import json
import re
import unittest
from pathlib import Path

from core import tool_labels as _labels  # noqa: E402
from core import verbosity as _verbosity  # noqa: E402
from core.catalogue_groups_data import GROUP_MEMBERS  # noqa: E402
from core.config_spec import ConfigSpec  # noqa: E402
from core.funnel.tools_registry import tools  # noqa: E402
from gui.style import THEMES  # noqa: E402
from gui.style_theme import build_stylesheet  # noqa: E402

_TREE = Path(__file__).resolve().parent.parent
_GUI = _TREE / "gui"


def _qt_available():
    try:
        import PySide6  # noqa: F401
        return True
    except ImportError:
        return False


def _load_breakpoints():
    spec = importlib.util.spec_from_file_location(
        "stage0f5_breakpoints", _GUI / "breakpoints.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


BP = _load_breakpoints()


def _read(relpath):
    return (_GUI / relpath).read_text(encoding="utf-8")


def _has_function(source, name):
    tree = ast.parse(source)
    return any(isinstance(node, ast.FunctionDef) and node.name == name
               for node in ast.walk(tree))


def _luminance(hex_color):
    hex_color = hex_color.lstrip("#")
    r, g, b = (int(hex_color[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = f(r), f(g), f(b)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(fg, bg):
    l1, l2 = sorted((_luminance(fg), _luminance(bg)), reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


# ----------------------------------------------------------------------
# Item 9 — Light theme
# ----------------------------------------------------------------------
class TestLightTheme(unittest.TestCase):
    def test_light_is_twelfth_theme(self):
        self.assertEqual(len(THEMES), 12)
        self.assertIn("Light", THEMES)
        self.assertEqual(
            sorted(THEMES),
            ["Amber", "Aurora", "Contrast", "Crimson", "Cyan", "Ember",
             "Graphite", "Light", "Mono", "Rose", "Sunset", "Violet"])

    def test_light_palette_exact(self):
        self.assertEqual(THEMES["Light"], {
            "accent": "#1D6FE0", "accent_2": "#2563EB",
            "highlight": "#E3F0FF", "bg": "#F7F9FC",
            "surface_1": "#FFFFFF", "surface_2": "#EDF1F7",
            "text": "#101826", "text_muted": "#4A5568",
            "text_faint": "#5F6B7A"})

    def test_light_text_contrast_aa(self):
        light = THEMES["Light"]
        bg = light["bg"]
        # Contrast-verified by computation at build time: text
        # 16.86, muted 7.14, faint 5.14 — all WCAG AA (>= 4.5).
        self.assertGreaterEqual(_contrast(light["text"], bg), 4.5)
        self.assertGreaterEqual(_contrast(light["text_muted"], bg), 4.5)
        self.assertGreaterEqual(_contrast(light["text_faint"], bg), 4.5)

    def test_light_stylesheet_builds_with_banner_rules(self):
        sheet = build_stylesheet("Light")
        self.assertGreater(len(sheet), 10000)
        self.assertIn("QFrame#setupBanner", sheet)
        self.assertIn("QProgressBar#setupBar", sheet)
        # The banner bar is the Light accent, not house cyan.
        self.assertIn("#1D6FE0", sheet)

    def test_light_stylesheet_scales_with_font_scale(self):
        base = build_stylesheet("Light", font_scale=1.0)
        scaled = build_stylesheet("Light", font_scale=1.5)
        self.assertIn("13px", base)
        self.assertIn("19.5px", scaled)
        self.assertNotIn("19.5px", base)

    def test_contrast_theme_holds(self):
        # Item 13: already DONE — pin it holding, do not rebuild.
        contrast = THEMES["Contrast"]
        self.assertEqual(contrast["bg"], "#000000")
        self.assertEqual(contrast["text"], "#FFFFFF")
        self.assertEqual(contrast["accent"], "#FFE600")

    def test_theme_application_wiring(self):
        # Every surface the first-pass renders caught leaking
        # house-dark chrome now takes the resolved theme.
        self.assertTrue(_has_function(
            _read("design_system/panels.py"), "set_theme"))
        self.assertTrue(_has_function(
            _read("window_pages_activity.py"), "_refresh_activity_theme"))
        self.assertTrue(_has_function(
            _read("pulse_page.py"), "set_palette"))
        self.assertTrue(_has_function(
            _read("overview_panel.py"), "set_palette"))
        self.assertTrue(_has_function(
            _read("senses_page.py"), "set_palette"))
        self.assertTrue(_has_function(
            _read("window_pages_views.py"), "_refresh_views_theme"))
        # The kicker no longer carries a scoped house-TEXT colour:
        # _page_shell's kicker sheet sets size + weight only (the
        # string survives only in the comment explaining the
        # removal). The Activity tab sheet legitimately sets
        # colours — from the RESOLVED theme variables.
        shell = _read("window_pages_activity.py")
        tree = ast.parse(shell)
        page_shell = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and node.name == "_page_shell")
        segment = ast.get_source_segment(shell, page_shell)
        for call in re.findall(r"setStyleSheet\((.*?)\)", segment, re.S):
            self.assertNotIn("color:", call)
        self.assertIn("font-weight: 600", segment)
        # The banner carries no scoped sheet of its own any more.
        sidebar = _read("window_shell_sidebar.py")
        self.assertIn('setObjectName("setupBar")', sidebar)
        self.assertNotIn("SURFACE_2", sidebar)


# ----------------------------------------------------------------------
# Item 10 — narrow window (compact tier)
# ----------------------------------------------------------------------
class TestCompactTier(unittest.TestCase):
    def test_window_minimum_is_640(self):
        self.assertEqual(BP.WINDOW_MINIMUM, (640, 500))

    def test_tier_boundaries(self):
        # P2: the one table (boundaries 1600/1152/962/770).
        self.assertEqual(BP.tier_for(639), "compact")
        self.assertEqual(BP.tier_for(640), "compact")
        self.assertEqual(BP.tier_for(769), "compact")
        self.assertEqual(BP.tier_for(770), "narrow")
        self.assertEqual(BP.tier_for(907), "narrow")
        self.assertEqual(BP.tier_for(908), "narrow")
        self.assertEqual(BP.tier_for(961), "narrow")
        self.assertEqual(BP.tier_for(962), "standard")
        self.assertEqual(BP.tier_for(1007), "standard")
        self.assertEqual(BP.tier_for(1008), "standard")

    def test_compact_floors(self):
        # P2: floors are the one table's column sums / centre.
        self.assertEqual(BP.stage_floor_for(640), 176)
        self.assertEqual(BP.stage_floor_for(908), 436)
        self.assertEqual(BP.stage_floor_for(1008), 424)
        self.assertEqual(BP.hero_min_width_for(640), 176)
        self.assertEqual(BP.hero_min_width_for(908), 272)
        self.assertEqual(BP.hero_min_width_for(1008), 260)
        self.assertEqual(BP.chat_floor_for(640), 240)
        self.assertEqual(BP.chat_floor_for(908), 300)
        self.assertEqual(BP.chat_floor_for(1008), 300)

    def test_compact_shell_minimum_fits_640(self):
        # P2: 64 rail + 56 page margins + 176 stage + 12 handle +
        # 240 chat = 548 <= 640 (with the chat floor wired; the
        # unwired 300 px chat minimum made it 672 and overflowed).
        total = (BP.SIDEBAR_WIDTH_COMPACT + BP.PAGE_MARGINS
                 + BP.STAGE_FLOOR_COMPACT + BP.SPLITTER_HANDLE
                 + BP.CHAT_FLOOR_COMPACT)
        self.assertEqual(total, 548)
        self.assertLessEqual(total, BP.WINDOW_MINIMUM[0])

    def test_chat_target_at_640(self):
        # Splitter avail at 640: 640 - 64 rail - 56 margins - 12
        # handle = 508. P2: the compact stage floor is the column
        # sum 176, so a stored 300 px chat fits whole and a 400 px
        # chat clamps to 332 (avail minus the 176 stage floor);
        # the chat never drops below its 240 compact floor.
        self.assertEqual(BP.chat_target(508, 300, 640), 300)
        self.assertEqual(BP.chat_target(508, 400, 640), 332)
        self.assertEqual(BP.chat_target(508, 240, 640), 240)

    def test_chat_floor_wired_onto_panel(self):
        # P21 root cause: chat_floor_for existed in the pure
        # logic but _apply_breakpoint_tier never applied it — the
        # panel kept its build-time 300 px minimum. The tier now
        # sets the panel minimum from the tier floor, and the
        # visualizer relaxes to the tier hero floor with it.
        frame = _read("window_shell_frame.py")
        self.assertIn("chat_floor_for", frame)
        self.assertIn("chat.setMinimumWidth(chat_floor_for(width))",
                      frame)
        self.assertIn(
            "visualizer.setMinimumWidth(hero_min_width_for(width))",
            frame)

    def test_approvals_row_wraps(self):
        # The five-chip Remembered-approvals row summed to a
        # 606 px minimum in one QHBoxLayout and clipped 34 px at
        # 640; it is a FlowLayout now (the E-F205 precedent).
        groups = _read("window_settings_groups.py")
        self.assertIn("from .design_system.flowlayout import FlowLayout",
                      groups)
        self.assertIn("allow_row = FlowLayout(spacing=6)", groups)

    def test_contacts_empty_state_wraps(self):
        # Re-render find: the Contacts empty-state item was a
        # 70-char single line and the list clipped it
        # mid-sentence; the Inbox list already wraps, Contacts
        # must too.
        # INTENTIONAL UPDATE (UI Phase 3, 2026-11-25): the
        # names-list is a card grid now — there is no list to
        # wrap. The empty state is a dedicated EmptyState
        # (sentence + suggested task + Add contact action), and
        # the wrap lives in that component: its sentence label
        # word-wraps by construction.
        views = _read("window_pages_views.py")
        self.assertIn(
            "self._views_contacts_empty = EmptyState(", views)
        empty = _read("design_system/empty.py")
        self.assertIn("self._sentence.setWordWrap(True)", empty)


class TestCompactSplitterMechanism(unittest.TestCase):
    def test_compact_splitter_floors_hold_at_640(self):
        if not _qt_available():
            self.skipTest("PySide6 not installed on this interpreter")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QSplitter, QWidget
        if QApplication.instance() is None:
            QApplication([])
        # The P21 geometry, as a mechanism: splitter avail 508
        # at 640, stage floor 176 (P2 column sum), chat floor
        # 240, target 300.
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setHandleWidth(BP.SPLITTER_HANDLE)
        stage = QWidget()
        chat = QWidget()
        stage.setMinimumWidth(BP.stage_floor_for(640))
        chat.setMinimumWidth(BP.chat_floor_for(640))
        split.addWidget(stage)
        split.addWidget(chat)
        avail = 640 - 64 - 56 - BP.SPLITTER_HANDLE
        target = BP.chat_target(avail, 300, 640)
        split.setSizes([avail - target, target])
        split.setFixedWidth(avail + BP.SPLITTER_HANDLE)
        split.show()
        QApplication.instance().processEvents()
        self.assertGreaterEqual(stage.width(), 176)
        self.assertGreaterEqual(chat.width(), 240)
        self.assertEqual(stage.width() + chat.width(), avail)
        split.deleteLater()

    def test_contacts_list_wraps_long_item(self):
        if not _qt_available():
            self.skipTest("PySide6 not installed on this interpreter")
        from PySide6.QtWidgets import QApplication, QListWidget
        if QApplication.instance() is None:
            QApplication([])
        lst = QListWidget()
        lst.setWordWrap(True)
        lst.addItem("No contact details stored yet — ask VYUK to save "
                    "a detail for someone.")
        lst.setFixedWidth(380)
        lst.show()
        QApplication.instance().processEvents()
        item = lst.item(0)
        # Wrapped: the item needs more than one line of height.
        self.assertGreater(lst.visualItemRect(item).height(), 20)
        lst.deleteLater()


# ----------------------------------------------------------------------
# Item 11 — verbosity control
# ----------------------------------------------------------------------
class TestVerbosity(unittest.TestCase):
    def test_config_field(self):
        fields = {f.name: f for f in dataclasses.fields(ConfigSpec)}
        self.assertIn("reply_verbosity", fields)
        self.assertEqual(
            fields["reply_verbosity"].metadata.get("env"),
            "VYUK_REPLY_VERBOSITY")
        self.assertEqual(ConfigSpec().reply_verbosity, "balanced")

    def test_config_spec_counts(self):
        fields = dataclasses.fields(ConfigSpec)
        env_backed = [f for f in fields if f.metadata.get("env")]
        # Stage 0 features batch 6: 112 -> 113 fields, 107 -> 108
        # env-backed (calendar_quiet_enabled,
        # VYUK_CALENDAR_QUIET_ENABLED).
        # UI upgrade Phase 1 (2026-11-24): 113 -> 115 fields, 108 -> 110
        # env-backed (home_city, VYUK_HOME_CITY; hud_profile,
        # VYUK_HUD_PROFILE).
        # Wave 2 Track A (Phase 11, BYOK): 115 -> 137 fields,
        # 110 -> 132 env-backed — one key + model + fast model +
        # monthly cap per BYOK provider (20) + groq_fast_model and
        # groq_monthly_cap_usd.
        self.assertEqual(len(fields), 137)
        self.assertEqual(len(env_backed), 132)

    def test_directives(self):
        self.assertNotEqual(
            _verbosity.reply_verbosity_directive("concise"), "")
        self.assertEqual(
            _verbosity.reply_verbosity_directive("balanced"), "")
        self.assertNotEqual(
            _verbosity.reply_verbosity_directive("detailed"), "")

    def test_output_caps(self):
        self.assertEqual(
            _verbosity.verbosity_max_output_tokens("concise"), 256)
        self.assertIsNone(
            _verbosity.verbosity_max_output_tokens("balanced"))
        self.assertIsNone(
            _verbosity.verbosity_max_output_tokens("detailed"))


# ----------------------------------------------------------------------
# Item 12 — larger-text mode
# ----------------------------------------------------------------------
class TestLargerText(unittest.TestCase):
    def test_choices_run_to_150(self):
        appearance = _read("window_settings_appearance.py")
        self.assertIn("(0.9, 1.0, 1.1, 1.15, 1.2, 1.3, 1.5)",
                      appearance)
        self.assertIn("1.0 / 1.15 / 1.3 / 1.5", appearance)

    def test_painted_widgets_scale(self):
        # Custom-painted text scales through set_font_scale on
        # every painted surface (the audit's dead-key claim was
        # wrong about the chrome key; the painted gap was real).
        for relpath in ("overview_panel.py", "senses_page.py",
                        "memory_web_widget.py", "skills_catalog_widget.py",
                        "skills_galaxy_canvas2d.py"):
            self.assertTrue(
                _has_function(_read(relpath), "set_font_scale"),
                f"{relpath} has no set_font_scale")

    def test_stylesheet_scales_base_sizes(self):
        # The chrome key was live (P7 proved it); the scale must
        # reach the new 150% choice, not stop at 120%.
        scaled = build_stylesheet("Light", font_scale=1.5)
        self.assertIn("19.5px", scaled)


# ----------------------------------------------------------------------
# Census unmoved (no new tools in batch 5)
# ----------------------------------------------------------------------
class TestCensusUnmoved(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.decls = {d["name"]: d for d in tools.get_declarations()}
        doc = (_TREE / "TOOLS_LOOPHOLES_AUDIT.md").read_text(
            encoding="utf-8")
        cls.totals = json.loads(re.search(
            r"AUDIT-TOTALS:\s*(\{[^}]*\})", doc).group(1))
        cls.counts = json.loads(re.search(
            r"AUDIT-COUNTS:\s*(\{[^}]*\})", doc).group(1))
        section_2c = doc[doc.index("## 2c."):doc.index("## 3.")]
        cls.rows_2c = re.findall(r"^\| `([a-z0-9_]+)` \|",
                                 section_2c, re.M)

    def test_totals(self):
        self.assertEqual(
            (self.totals["total"], self.totals["read"],
             self.totals["effectful"], self.totals["confirm_gated"],
             self.totals["already_verified_in_handler"]),
            (TOOL_COUNT, READ_COUNT, EFFECTFUL_COUNT, CONFIRM_COUNT, 422))  #Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7/B-14 (2026-12-04): census 775/2134/388/387/171 -> 775/2137/388/387/172 — mic_control joins the confirm gate (free -> confirm); mic_control + set_process_priority + firewall_control gain a confirm schema property (in-handler confirm checks; firewall_control's schema lived in a different file and was missed in 3a18cfc, fixed in the follow-up); Phase 10d (2026-12-04): census 775/2137/388/387/172 -> 779/2162/388/391/172; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 868 -> 930; 452 -> 493; 416 -> 437; 230 -> 261; 380 -> 421 # Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892, 808 -> 933 — NG-1 + NG-3; Pin sweep (2026-12-06): already_verified_in_handler 421 -> 422 — NG-3 creative_rights_update: SQLite rowcount verifies the write inside the handler

    def test_params_grouped_closed(self):
        total_params = sum(
            len(d.get("parameters", {}).get("properties", {}))
            for d in self.decls.values())
        grouped = sum(len(v) for v in GROUP_MEMBERS.values())
        closed = sum(
            1 for d in self.decls.values()
            if d.get("parameters", {}).get("additionalProperties")
            is False)
        self.assertEqual(total_params, PARAM_COUNT)  #Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7/B-14 (2026-12-04): census 775/2134/388/387/171 -> 775/2137/388/387/172 — mic_control joins the confirm gate (free -> confirm); mic_control + set_process_priority + firewall_control gain a confirm schema property (in-handler confirm checks; firewall_control's schema lived in a different file and was missed in 3a18cfc, fixed in the follow-up); Phase 10d (2026-12-04): census 775/2137/388/387/172 -> 779/2162/388/391/172; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # Wave 3c wiring fix (2026-12-06): 2348 -> 2351 — 3 new props (provider on get_spend_meter, test_provider_key, delete_api_key); Wave 2 wiring fix (2026-12-06): 2337 -> 2348 — stop_goal (1 prop; re-bases the stale 2337 pin, live was 2347 at the 421f0a9 merge); Pin sweep (2026-12-06): 2351 -> 2461; Pin sweep (2026-12-10): 2466 -> 2468 — file_control gains content (Bug 6 drift, present at 8917334) + open_path gains confirm (audit batch)
        self.assertEqual(grouped, GROUPED_COUNT)  #Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; UI Phase 2 (2026-11-25): grouped 769 -> 772 — click_anywhere + 2 plugin tools join the catalogue; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7/B-14 (2026-12-04): census 775/2134/388/387/171 -> 775/2137/388/387/172 — mic_control joins the confirm gate (free -> confirm); mic_control + set_process_priority + firewall_control gain a confirm schema property (in-handler confirm checks; firewall_control's schema lived in a different file and was missed in 3a18cfc, fixed in the follow-up); Phase 10d (2026-12-04): census 775/2137/388/387/172 -> 779/2162/388/391/172; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # Wave 3c wiring fix (2026-12-06): 863 -> 868 — 5 new Phase 18 voice tools; Wave 2 wiring fix (2026-12-06): 862 -> 863 — stop_goal; Pin sweep (2026-12-06): 868 -> 930; Pin sweep (2026-12-10): 933 -> 934 — check_update_download_progress grouped under Built-in
        self.assertEqual(closed, CLOSED_SCHEMA_COUNT)  #Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7/B-14 (2026-12-04): census 775/2134/388/387/171 -> 775/2137/388/387/172 — mic_control joins the confirm gate (free -> confirm); mic_control + set_process_priority + firewall_control gain a confirm schema property (in-handler confirm checks; firewall_control's schema lived in a different file and was missed in 3a18cfc, fixed in the follow-up); Phase 10d (2026-12-04): census 775/2137/388/387/172 -> 779/2162/388/391/172; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # Wave 3c wiring fix (2026-12-06): 862 -> 867 — 5 new tools, all closed schemas; Wave 2 wiring fix (2026-12-06): 861 -> 862 — stop_goal; Pin sweep (2026-12-06): 867 -> 929; Pin sweep (2026-12-10): 932 -> 933 — check_update_download_progress has a closed schema

    def test_section_2c_rows_labels(self):
        self.assertEqual(len(self.rows_2c), EFFECTFUL_COUNT)  #Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 18 §5e (2026-12-05): census 779/2162/388/391/172 -> 780/2165/388/392/173 — my_data added (T2, confirm-gated, effectful, 3 props); Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): §2c rows 393 -> 394 (one row for fix_pc, A9-measure); census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219; Phase 15 fix-up (2026-12-05): §2c rows 394 -> 395 (one row for index_photos, A4-filestat); Wave 3 load-bearing merge (2026-12-05): §2c rows 395 -> 400 (five rows: reflex_game, phone_link_call, resume_task, resume_goal, forget_lesson); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # Wave 3c wiring fix (2026-12-06): 450 -> 452 — delete_api_key + disconnect_google (2 new effectful); Wave 2 wiring fix (2026-12-06): 449 -> 450 — stop_goal; Pin sweep (2026-12-06): 452 -> 493; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892 — NG-1 + NG-3
        self.assertEqual(len(set(self.rows_2c)), EFFECTFUL_COUNT)  #Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 18 §5e (2026-12-05): census 779/2162/388/391/172 -> 780/2165/388/392/173 — my_data added (T2, confirm-gated, effectful, 3 props); Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): §2c rows 393 -> 394 (one row for fix_pc, A9-measure); census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219; Phase 15 fix-up (2026-12-05): §2c rows 394 -> 395 (one row for index_photos, A4-filestat); Wave 3 load-bearing merge (2026-12-05): §2c rows 395 -> 400 (five rows: reflex_game, phone_link_call, resume_task, resume_goal, forget_lesson); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # Wave 3c wiring fix (2026-12-06): 450 -> 452 — delete_api_key + disconnect_google (2 new effectful); Wave 2 wiring fix (2026-12-06): 449 -> 450 — stop_goal; Pin sweep (2026-12-06): 452 -> 493; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892 — NG-1 + NG-3
        self.assertEqual(len(_labels.TOOL_FRIENDLY_NAMES), 835)  # Wave 3c wiring fix (2026-12-06): 787 -> 792 — 5 new friendly names; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): tool labels 706 -> 709 (summarise_meeting_recording, summarise_youtube_video, fix_pc); census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219; Phase 15 fix-up (2026-12-05): tool labels 709 -> 710 (index_photos); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # Wave 2 wiring fix (2026-12-06): 786 -> 787 — stop_goal; Pin sweep (2026-12-06): 792 -> 831; Pin sweep (2026-12-10): 834 -> 835 — check_update_download_progress has a friendly label

    def test_profiles(self):
        from core.funnel import tool_profiles as profiles  # noqa: E402
        self.assertEqual(
            len(profiles.profile_declarations(tools, "desktop")), DESKTOP_OFFERED_COUNT)  # Run #35 Bug 2 (2026-12-09): 76 -> 86 -> 110 (full-crack close)


if __name__ == "__main__":
    unittest.main()
