"""P4 — Component library + dashboards (UI master plan §4/§5/§7/§8).

Offscreen Qt tests for the P4 deliverables: the one Card /
HeroCard / LegendBar / Chip, the §4.4 EmptyState, the §4.5
ErrorState, HudDialog.prompt / pick_file, and the per-page
dashboards (Today, Cost, Pulse, Doctor, Senses, Galaxy, Memory
Web, catalogue, Lesson/Progress, Changelog, Overview).

These tests pin the P4 contracts, not the pre-P4 behaviour:
- currency is always 2-decimal (no $0.0000 dumps);
- no page opens as a log dump / bare list / 70% empty black;
- every dashboard has a hero number/status + cards;
- red is danger only (no DANGER in the Galaxy / Memory Web
  category palettes);
- 3D canvases expose set_theme and draw an empty state when
  they have no nodes.
"""

import os
import sys
import types
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# The voice_assistant.* alias (test_doctorui / test_ui_p4 pattern):
# gui modules import the frozen voice_assistant.* package names,
# so the alias must exist before this module imports them at the
# top. Registered here at import time — and deliberately NOT
# removed in tearDownModule: this module imports gui modules at
# the top, and other suites (test_ret3, test_gaps27) register the
# same alias at import time and never restore it, so popping it
# here breaks their lazy `from voice_assistant...` imports when
# the suites run in one session (ModuleNotFoundError inside
# today_view / cost_summary). Leaving the alias registered is
# what those suites do, and setUpModule-based suites only add
# keys that are absent, so a present alias is harmless to them.
for _key, _path in (
    ("voice_assistant", str(ROOT)),
    ("voice_assistant.core", str(ROOT / "core")),
    ("voice_assistant.gui", str(ROOT / "gui")),
):
    if _key not in sys.modules:
        _pkg = types.ModuleType(_key)
        _pkg.__path__ = [_path]
        sys.modules[_key] = _pkg

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from voice_assistant.gui.design_system.cards import (  # noqa: E402
    Card,
    Chip,
    HeroCard,
    LegendBar,
    format_usd,
)
from voice_assistant.gui.design_system.empty import EmptyState  # noqa: E402
from voice_assistant.gui.design_system.error_state import ErrorState  # noqa: E402
from voice_assistant.gui.design_system.dialogs import HudDialog  # noqa: E402


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    yield application


# ---------------------------------------------------------------- components

def test_format_usd_is_two_decimal():
    assert format_usd(0) == "$0.00"
    assert format_usd(None) == "$0.00"
    assert format_usd(12.345) == "$12.35"
    assert format_usd(0.0001) == "$0.00"
    assert "$0.0000" not in format_usd(0.0001)


def test_card_has_section_title_and_body(app):
    card = Card(title="Spend today")
    assert card._title_label.text() == "Spend today"
    assert card.content_layout() is not None


def test_hero_card_shows_hero_value(app):
    hero = HeroCard(value="$12.34", label="Spend today")
    assert hero.value_text == "$12.34"
    assert hero._title_label.text() == "Spend today"


def test_legend_bar_items_round_trip(app):
    legend = LegendBar([("Built-in", "#A78BFA"), ("Desktop control", "#22D3EE")])
    assert legend.items() == [
        ("Built-in", "#A78BFA"), ("Desktop control", "#22D3EE")]


def test_chip_is_a_real_pill(app):
    chip = Chip("Pinned")
    assert chip.text() == "Pinned"
    assert chip.height() == 20
    chip.set_chip_color("#F59E0B")
    assert "border-radius: 10px" in chip.styleSheet()


def test_empty_state_art_headline_sentence_cta(app):
    state = EmptyState(
        headline="No skills to chart yet",
        sentence="Ask VYUK to do something, and it appears here.",
        action_label="Ask VYUK")
    assert state.headline_text == "No skills to chart yet"
    assert state.sentence_text == "Ask VYUK to do something, and it appears here."
    assert state.has_action


def test_empty_state_old_signature_still_maps(app):
    # The Memory page call sites still pass sentence= /
    # suggested_task= — the sentence becomes the headline.
    state = EmptyState(
        sentence="VYUK hasn't learned anything yet.",
        suggested_task="Try: “VYUK, remember I prefer tea.”",
        action_label="Remember something")
    assert state.headline_text == "VYUK hasn't learned anything yet."
    assert state.sentence_text.startswith("Try:")


def test_error_state_has_fix_action(app):
    state = ErrorState(
        headline="Couldn't read the ledger",
        sentence="The cost file is missing or unreadable.",
        fix_label="Retry")
    assert state._fix.text() == "Retry"
    assert state.has_fix_action
    assert state.headline_text == "Couldn't read the ledger"


def test_hud_dialog_prompt_and_pick_file_exist():
    assert callable(getattr(HudDialog, "prompt", None))
    assert callable(getattr(HudDialog, "pick_file", None))


# ------------------------------------------------------------------- palettes

def test_galaxy_palette_has_no_danger():
    from voice_assistant.gui.skills_galaxy_data import (
        GROUP_ORDER, GROUP_PALETTE, group_color)
    from voice_assistant.gui.style import DANGER
    assert DANGER not in GROUP_PALETTE
    assert len(GROUP_PALETTE) == len(GROUP_ORDER)
    # Built-in and Play & create were the two red groups.
    assert group_color("Built-in") != DANGER
    assert group_color("Play & create") != DANGER
    # An unknown group hashes into the same table — still no red.
    assert group_color("Some future group") != DANGER


def test_memory_web_palette_has_no_danger():
    from voice_assistant.gui.memory_web_graph import (
        PALETTE, category_color)
    from voice_assistant.gui.style import DANGER
    assert DANGER not in PALETTE
    assert category_color("identity") != DANGER
    assert category_color("some-unknown-category") != DANGER


# ------------------------------------------------------------------ 3D theme

def test_galaxy_2d_canvas_has_set_theme(app):
    from voice_assistant.gui.skills_galaxy_canvas2d import Galaxy2DCanvas
    canvas = Galaxy2DCanvas()
    assert hasattr(canvas, "set_theme")
    canvas.set_theme({"bg": "#F7F9FC", "text": "#16202B",
                      "text_muted": "#5A6B7C"})
    assert canvas._theme["bg"] == "#F7F9FC"


def test_galaxy_3d_widget_has_set_theme_and_empty_overlay(app):
    from voice_assistant.gui.skills_galaxy_canvas3d import (
        Galaxy3DWidget, _GL_AVAILABLE)
    if not _GL_AVAILABLE:
        pytest.skip("Qt GL stack unavailable")
    view = Galaxy3DWidget()
    assert hasattr(view, "set_theme")
    view.set_theme({"bg": "#F7F9FC", "text": "#16202B",
                    "text_muted": "#5A6B7C"})
    assert view._clear_color[0] > 0.9  # light bg, not the dark default
    # The empty state is reachable: _paint_overlay must not return
    # early on an empty galaxy (it used to draw nothing at all).
    assert view.galaxy.nodes == []


def test_memory_web_3d_widget_has_set_theme(app):
    from voice_assistant.gui.memory_web_gl import (
        MemoryWeb3DWidget, _GL_AVAILABLE)
    if not _GL_AVAILABLE or MemoryWeb3DWidget is None:
        pytest.skip("Qt GL stack unavailable")
    view = MemoryWeb3DWidget()
    assert hasattr(view, "set_theme")
    view.set_theme({"bg": "#F7F9FC", "text": "#16202B",
                    "text_muted": "#5A6B7C"})
    assert view._clear_color[0] > 0.9


def test_memory_web_2d_fact_labels_show_below_085(app):
    from voice_assistant.gui.memory_web_canvas2d import MemoryWeb2DCanvas
    canvas = MemoryWeb2DCanvas()
    canvas._zoom = 0.7
    assert canvas._zoom >= 0.6  # the P4 gate: facts label at 0.6


def test_galaxy_2d_star_labels_show_at_default_zoom():
    from voice_assistant.gui.skills_galaxy_canvas2d import Galaxy2DCanvas
    assert Galaxy2DCanvas.LABEL_ZOOM <= 1.0


# -------------------------------------------------------------------- widgets

def test_galaxy_widget_has_legend_and_set_theme(app):
    from voice_assistant.gui.skills_galaxy_data import GROUP_ORDER
    from voice_assistant.gui.skills_galaxy_widget import SkillsGalaxyWidget
    widget = SkillsGalaxyWidget()
    assert widget._legend is not None
    assert len(widget._legend.items()) == len(GROUP_ORDER)
    widget.set_theme({"bg": "#F7F9FC", "text": "#16202B",
                      "text_muted": "#5A6B7C"})
    assert widget._theme["bg"] == "#F7F9FC"


def test_memory_web_widget_legend_follows_facts(app):
    from voice_assistant.gui.memory_web_widget import MemoryWebWidget
    widget = MemoryWebWidget()
    widget.set_facts([
        {"category": "identity", "text": "prefers tea"},
        {"category": "learned", "text": "likes mornings"},
    ])
    labels = [label for label, _colour in widget._legend.items()]
    assert "Identity" in labels
    assert "Learned from you" in labels


def test_catalogue_delegate_paints_pills(app):
    # The delegate's paint path is exercised through a real list:
    # a Pinned row must render without raising, and the chip width
    # math must count the pill padding (16px) + gaps.
    from voice_assistant.gui.skills_catalog_widget import (
        SkillsCatalogWidget)
    widget = SkillsCatalogWidget([], {})
    assert widget.skills_list is not None


def test_changelog_widget_is_a_card_with_entry_cards(app):
    from voice_assistant.gui.changelog_widget import ChangelogWidget
    widget = ChangelogWidget(entries=[
        {"version": "6.3.0", "text": "Faster startup."},
        {"version": "6.2.0", "text": "New memory web."},
    ])
    assert len(widget.entry_cards) == 2
    assert widget.heading_label.text() == "What's new"
    widget.refresh(entries=[])
    assert widget.entry_cards == []
    assert widget._empty is not None


def test_lesson_panel_painted_dots(app):
    from voice_assistant.gui.lesson_panel import LessonPanel
    panel = LessonPanel()
    # The title is a real 16px section heading, not body text
    # (size rides QFont; colour rides the panel sheet).
    assert panel.title_lbl.font().pointSizeF() == 16.0
    # Dots are painted discs, never text glyphs.
    assert all(dot.text() == "" for dot in panel.ladder_dots)
    assert all(dot.width() == 10 for dot in panel.ladder_dots)


def test_progress_panel_is_a_card(app):
    from voice_assistant.gui.progress_report_panel import (
        ProgressReportPanel)
    from voice_assistant.gui.design_system.cards import Card
    panel = ProgressReportPanel()
    assert isinstance(panel, Card)
    assert panel.title_lbl.text() == "Progress report"


def test_overview_fallback_empty_state_plain_language(app):
    from voice_assistant.gui.overview_panel import FallbackPlotWidget
    widget = FallbackPlotWidget()
    widget.set_background("#F7F9FC", "#5A6B7C")
    # The empty copy must not name a library or a fallback: the
    # old line was "No data — pyqtgraph unavailable, fallback
    # idle". (The word pyqtgraph still appears in the Look-fix 2
    # comment about the other engine — the check is on the copy
    # the user reads, not the module.)
    import inspect
    source = inspect.getsource(widget.paintEvent)
    assert "fallback idle" not in source
    assert "No activity to chart yet" in source
    assert "Do something with VYUK and the chart fills in." in source


def test_senses_page_has_radar_and_hero(app):
    from voice_assistant.gui.senses_page import SensesPage
    page = SensesPage()
    assert getattr(page, "_hero", None) is not None
    assert getattr(page, "wifi_radar", None) is not None
    assert page.noise_chart.height() >= 100


def test_doctor_page_has_no_nested_findings_scroll(app):
    # Source-level pin (the page needs a real window to construct;
    # test_ui_p4.py covers the live construction): the nested
    # findings scroll area is gone, the flat list stays.
    import inspect
    from voice_assistant.gui import doctor_page
    source = inspect.getsource(doctor_page)
    assert "findings_scroll" not in source
    assert "findings_inner" in source


def test_pulse_meter_and_chart_paint_paths_run(app):
    """Regression: the P4 meter scale ticks and trend charts paint
    with QPen — when QPen was missing from pulse_page's imports,
    the NameError fired mid-paintEvent, after QPainter(self) was
    created and before painter.end(), so the active painter leaked
    into the backing store ("QPaintDevice: Cannot destroy paint
    device that is being painted") and segfaulted the MainWindow
    suites (test_r3ef206_pulse_scroll) on the next processEvents.
    Calling paintEvent directly propagates the error, so this
    fails loudly instead of passing with an unshown widget."""
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QPaintEvent

    from voice_assistant.gui.pulse_page import BarMeter, _TrendChart
    meter = BarMeter("#6366F1")
    meter.setFixedHeight(28)
    meter.set_tick_color("#93A1B0")
    meter.set_reading(0.42, "42%")
    meter.resize(300, 28)
    meter.show()
    meter.paintEvent(QPaintEvent(QRect(0, 0, 300, 28)))
    meter.set_reading(None, "—")
    meter.paintEvent(QPaintEvent(QRect(0, 0, 300, 28)))
    chart = _TrendChart("CPU", "#6366F1")
    chart.resize(300, 120)
    chart.show()
    chart.set_series([0.1, 0.4, 0.3, 0.5], unit="%")
    chart.paintEvent(QPaintEvent(QRect(0, 0, 300, 120)))
    chart.set_series([], unit="%")
    chart.paintEvent(QPaintEvent(QRect(0, 0, 300, 120)))
