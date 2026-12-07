"""Window-size breakpoints (UI programme; P2 single layout table).

Pure logic, no Qt imports: every function here is unit-testable on
any interpreter, and the shell applies the results to real widgets.

P2 (UI master plan §6.5 / §7 A4) — ONE layout authority, ONE table.
Before P2 there were two competing systems: the shell tiers
(908/1008, stage floors 420/320/240, chat floor 300/240) and the
HUD §5 tiers (boundaries 1600/1152/962/770, chat 620/400, sidebar
220/170/200/64/64, rail/centre/right columns). They disagreed about
every width, so between tiers the stage pooled void (the centre
was pinned to its sizeHint by a layout alignment while the stage
grew) and a drag could re-pin the chat. The shell system is now
REMAPPED onto the HUD table — there is no second breakpoint
system left. Every width function below reads the one table
``_LAYOUT_TIERS``; the old shell names survive only as derived
values (``stage_floor_for`` is the column sum, ``hero_min_width_for``
is the centre column, ``chat_floor_for`` is the table's chat floor)
so pre-HUD callers (the frame fallback, other pages) keep working
against the same numbers the Home HUD uses.

Tiers (window WIDTH drives reflow; height is absorbed uniformly by
scroll-safe pages at every height, so height has no tier switch):
- ULTRAWIDE, width >= 1600: sidebar 220, chat 620, rail 280,
  centre 600, right 180. Stage floor 1060.
- WIDE, 1152 <= width < 1600: sidebar 170, chat 400, rail 200,
  centre 348, right 150. Stage floor 698. (1280 and 1400/1599
  live here: between 1152 and 1600 the centre EXPANDS past its
  348 minimum into whatever the stage has left — the columns sum
  to the stage width at every width in the tier, never a pooled
  void; the chat stays pinned at its tier value.)
- STANDARD, 962 <= width < 1152: sidebar 200, chat 400, rail
  collapsed, centre 260, right 164. Stage floor 424.
- NARROW, 770 <= width < 962: sidebar 64 (icon rail), chat 400,
  rail collapsed, centre 272, right 164. Stage floor 436.
- COMPACT, width < 770: sidebar 64, chat 400 (a minimum, not a
  pin — the splitter is vertical here), rail collapsed,
  centre 176, right hidden. Stage floor 176.

The sidebar is the 64 px icon rail below ``RAIL_WIDTH`` (962),
not below the old 908 — the rail threshold is the tier boundary
where the sidebar row itself becomes 64. The vertical
orientation switch stays at the compact boundary (770).

Window minimum (640, 500): width is the COMPACT derivation
(64 rail + 56 margins + 176 stage + 12 handle + 240 chat = 548
<= 640); height 500 fits both measured work-area heights
(1366x768@125% ~1092x576, 200%@1080p ~960x516) with slack
while keeping titlebar + header + home strip + composer + a
scroll viewport visible.

Default size: min(1108, availW - 40) x min(750, availH - 40), so
the owner's 1920x1080@125% machine still opens at exactly
1108x750 while compact displays get a fitting default. (The
plan's "80% of the work area, minimum 1280x800" default is NOT
adopted: a 1280x800 minimum does not fit the measured compact
work areas above, so it would open off-screen on small
displays. Recorded as a P2 note, not silently changed.)
"""

from __future__ import annotations

# One row per tier: (min width, name, sidebar, chat, rail, centre,
# right, chat floor). Rail None means the left rail collapses;
# right 0 means the right column hides. Widths are the §5 table,
# verbatim; the chat floor is 300 except compact (240 — the chat
# stays fully usable at 240: the composer wraps, messages scroll).
_LAYOUT_TIERS: tuple[tuple[int, str, int, int, int | None, int, int, int], ...] = (
    (1600, "ultrawide", 220, 620, 280, 600, 180, 300),
    (1152, "wide", 170, 400, 200, 348, 150, 300),
    (962, "standard", 200, 400, None, 260, 164, 300),
    (770, "narrow", 64, 400, None, 272, 164, 300),
    (0, "compact", 64, 400, None, 176, 0, 240),
)

# Tier boundaries, as names (the old shell constants, remapped):
# COMPACT_WIDTH is the compact tier's top (vertical orientation
# below it); RAIL_WIDTH is where the sidebar becomes the 64 px
# icon rail. COMFORT_WIDTH (1008) is deleted — it was the old
# shell's comfort boundary and no longer exists.
COMPACT_WIDTH = 770
RAIL_WIDTH = 962

SIDEBAR_WIDTH = 220
SIDEBAR_WIDTH_COMPACT = 64
PAGE_MARGINS = 56
SPLITTER_HANDLE = 12
CHAT_FLOOR = 300
CHAT_FLOOR_COMPACT = 240
# Derived stage floors, kept as names for the one test that sums
# the compact derivation (test_stage0f5): the compact stage floor
# is the compact column sum (0 + 176 + 0).
STAGE_FLOOR_COMPACT = 176
WINDOW_MINIMUM = (640, 500)
DEFAULT_SIZE = (1108, 750)
DEFAULT_MARGIN = 40


def _tier_row(width: int) -> tuple[int, str, int, int, int | None, int, int, int]:
    """The single table's row for this window width."""
    for row in _LAYOUT_TIERS:
        if width >= row[0]:
            return row
    return _LAYOUT_TIERS[-1]


def tier_for(width: int) -> str:
    """Width tier name, from the one table: "compact" below 770,
    "narrow" below 962, "standard" below 1152, "wide" below 1600,
    else "ultrawide"."""
    return _tier_row(width)[1]


def stage_floor_for(width: int) -> int:
    """Stage minimum width at this window width: the tier's
    column budgets summed (rail + centre + right). This is the
    old shell ``stage_floor_for`` remapped onto the one table —
    1060 / 698 / 424 / 436 / 176, not the old 420 / 320 / 240."""
    _min_w, _name, _sb, _chat, rail, centre, right, _cf = _tier_row(width)
    return (rail or 0) + centre + right


def hero_min_width_for(width: int) -> int:
    """Hero minimum width at this window width: the tier's centre
    column. Must relax with the stage floor — a hero minimum
    wider than the centre column would let the splitter clamp
    the chat below its floor."""
    return _tier_row(width)[5]


def chat_floor_for(width: int) -> int:
    """Chat minimum width at this window width: 240 in the
    compact tier (the chat stays fully usable — the composer
    wraps, messages scroll), 300 elsewhere."""
    return _tier_row(width)[7]


def chat_target(avail: int, target: int, width: int) -> int:
    """Splitter chat width for a window of this width: the
    requested target (frozen 400 at first show, else the stored /
    dragged / current width) clamped to [tier chat floor, avail
    minus the tier's stage floor]. Preserves the drag-preserved
    width across tier boundaries (a drag down through a boundary
    keeps the chat width while the stage shrinks continuously:
    no cliff, no jump)."""
    floor = chat_floor_for(width)
    stage_floor = stage_floor_for(width)
    avail = max(0, avail)
    clamped = max(floor, min(target, avail - stage_floor))
    # Never wider than the available space: with a tiny avail
    # (smaller than floor + stage floor) the floor alone would
    # overrun it, so the avail itself is the ceiling.
    return min(clamped, avail)


def default_window_size(avail_w: int, avail_h: int) -> tuple[int, int]:
    """Initial window size for an available geometry: the frozen
    default, pulled inside the work area with a 40 px margin.
    Floored at the window minimum when the work area can hold it
    (Qt's minimum-size enforcement used to be the only clamp, and
    a tiny avail could drive the size negative); on a pathological
    work area the floor is the work area itself, never below 1."""
    w = min(DEFAULT_SIZE[0], avail_w - DEFAULT_MARGIN)
    h = min(DEFAULT_SIZE[1], avail_h - DEFAULT_MARGIN)
    w = max(w, min(WINDOW_MINIMUM[0],
                   max(avail_w - DEFAULT_MARGIN, 1)))
    h = max(h, min(WINDOW_MINIMUM[1],
                   max(avail_h - DEFAULT_MARGIN, 1)))
    return (w, h)


# ---------------------------------------------------------------- UI P1 §5
# Screenshot sizes (ruling 2026-11-24, Aayur — supersedes the
# 2026-11-23 "don't increase the orb" ruling and the old §5
# budgets). The orb grows to 19.5% of the window width at every
# tier, funded by the chat (400 -> ~230 at 1280), the sidebar
# (200 -> ~170) and the right rail (180 -> ~150); the left rail
# grows (180 -> ~224). The 1024/900/640 rows are unchanged from
# the old §5. Tier boundaries are the midpoints between the
# table's window widths, so a resize to exactly 1280 / 1920 /
# 1024 / 900 / 640 lands on its own tier.
#
# Wide-chat revision (2026-12-02, branch home-chat-wide — NOT
# yet verified on real Windows, do NOT merge to main until the
# owner has seen it render): the 1920 and 1280 rows are
# re-balanced so the chat is wide, like the owner's screenshot 2.
# Measured from the two screenshots (both ~1911 px wide):
# screenshot 1 (current) has a ~300 px chat and its Ask bar
# clipped at the right edge; screenshot 2 (wanted) has a ~618 px
# chat, Briefing ending at ~1290 px, and the Ask bar fully
# inside. Option A (centre-expanding only) failed here because
# the old rows summed exactly to the window width, so the centre
# could only gain ~0-8 px. The new rows fund the wide chat from
# the stage instead of the orb: the orb is unchanged (19.5%),
# the centre stays wide enough for it (600 at 1920, 348 at
# 1280 — orb 374 / 250 px, rings 1.22x = 456 / 305 px), the
# rail keeps its telemetry (280 / 200 px) and the right column
# keeps the Briefing (180 / 150 px, as in screenshot 2).
# The per-tier TOTALS are unchanged, so between-tier behaviour
# is no worse than before: sidebar + stage + chat + 12 px
# splitter handle = 1912 at 1920 (220 + 1060 + 620 + 12) and
# 1280 at 1280 (170 + 698 + 400 + 12).
ORB_DIAMETER_FRACTION = 0.195

# (window width, sidebar, chat, rail, centre, right); rail None
# means the left rail collapses into the header cluster + an
# overlay toggle (1024/900); right 0 at 640 means the single
# column of the orientation switch. Widths are the §5 table,
# verbatim. Kept as the HUD-facing spelling of _LAYOUT_TIERS
# (same values, same order) so the §5 references in the HUD
# and its tests keep reading the table they name.
_HUD_TIERS: tuple[tuple[int, int, int, int | None, int, int], ...] = (
    (1920, 220, 620, 280, 600, 180),
    (1280, 170, 400, 200, 348, 150),
    (1024, 200, 400, None, 260, 164),
    (900, 64, 400, None, 272, 164),
    (640, 64, 400, None, 176, 0),
)


def _hud_tier(width: int) -> tuple[int, int, int, int | None, int, int]:
    """The §5 row for this window width. Boundaries are the
    midpoints between the table's window widths, so a resize
    to exactly 1280 / 1920 / 1024 / 900 / 640 lands on its
    own tier."""
    if width >= 1600:
        return _HUD_TIERS[0]
    if width >= 1152:
        return _HUD_TIERS[1]
    if width >= 962:
        return _HUD_TIERS[2]
    if width >= 770:
        return _HUD_TIERS[3]
    return _HUD_TIERS[4]


def hud_sidebar_for(width: int) -> int:
    """Sidebar width at this window width (§5).

    Run #28 (2026-12-08): the tier value is the fallback, not
    the ceiling. The sidebar's own content (wake toggle,
    privacy card) needs the full 220, and the tier's 170 at the
    wide tier clipped it on a 1536 window — while the layout
    already reserves a 220 rail slot (the stack starts at
    x=220). So the sidebar takes 220 whenever the window can
    still afford the stage minimum + chat target + handle
    after it; otherwise it falls back to the tier value, which
    is what makes the §5 budget sum exactly at the tier's
    reference width (170 + 698 + 400 + 12 = 1280).
    """
    tier_sb = _hud_tier(width)[1]
    if tier_sb >= SIDEBAR_WIDTH:
        return tier_sb
    need = hud_stage_min_for(width) + hud_chat_for(width) + 12
    if width - need >= SIDEBAR_WIDTH:
        return SIDEBAR_WIDTH
    return tier_sb


def hud_chat_for(width: int) -> int:
    """Chat-panel target width at this window width (§5)."""
    return _hud_tier(width)[2]


def hud_columns_for(width: int) -> tuple[int | None, int, int]:
    """(rail, centre, right) column widths at this window width
    (§5). Rail None means the left rail is collapsed."""
    row = _hud_tier(width)
    return (row[3], row[4], row[5])


def hud_stage_min_for(width: int) -> int:
    """Stage minimum width at this window width (§5): the column
    budgets summed (the 8 px column gaps are internal insets,
    so the stage is exactly the sum)."""
    rail, centre, right = hud_columns_for(width)
    return (rail or 0) + centre + right


def hud_orb_diameter_for(width: int) -> int:
    """Orb body diameter at this window width (§5): 19.5% of the
    window width. H-02/H-18: the orb never exceeds this size,
    even when columns collapse and the centre takes the full
    width — it is a max, not a target to fill."""
    return round(width * ORB_DIAMETER_FRACTION)


def hud_visualizer_height_for(width: int) -> int:
    """Visualizer widget height at this window width: tall
    enough for the §5 orb + its gold / faint rings at rest
    (outermost ring 1.22 x the body radius) with a small
    margin. The listening swell may clip the faint rings
    slightly at peak voice energy — a transient, noted in
    the Phase 1 report, not a layout defect."""
    diameter = hud_orb_diameter_for(width)
    return int(diameter * 1.22) + 8
