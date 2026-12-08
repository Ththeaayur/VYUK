"""Design tokens for VYUK (split from gui/style.py, GUI split #6).

All UPPER constants, font stacks, font-file tuples, and
first_font_family. No Qt state; importable headlessly.
"""

import os

# ------------------------------------------------------------- design tokens
# P1 (Design System v2): the canonical tokens below are the v2
# system (§3.1–3.4). Names marked LEGACY are the pre-v2 spellings:
# they stay defined ONLY because the generated QSS template and
# core/tokens_theme.py (INV-11 proof, test_commanddeck_phaseB)
# still pin their values, and ~105 use sites outside P1's owned
# files import them. Deleting them is a named P9 follow-up once
# the QSS migrates to SURFACE_L1/L2 and core/tokens_theme.py is
# re-pinned — it cannot be done inside P1 without breaking the
# INV-11 byte-identity proof. New code uses the v2 names only.
# Spacing lives on a 4-pt rhythm; radii and the type scale have one
# home so pages stop drifting apart.
SPACING_XS = 4
SPACING_SM = 8
SPACING_MD = 12
SPACING_LG = 16
SPACING_XL = 24
SPACING_XXL = 32
SPACING_HERO = 48
# The 4pt grid, in order — every margin/padding/gap in gui/ must
# be one of these values (density scales the grid, never a
# literal; see scaled_spacing()).
SPACING_GRID = (4, 8, 12, 16, 24, 32, 48)

# Radius scale (§3.3) — one value per element class. Pills are
# NEVER a literal: pill_radius(height) computes half the height
# (Qt does not clamp an oversized radius — it renders square).
RADIUS_XS = 4    # scrollbar thumb, tiny badges, slider groove
RADIUS_SM = 8    # small controls, menu items, palette rows, tooltips
RADIUS_MD = 12   # inputs, text fields, code blocks, list-item selection
RADIUS_LG = 16   # cards, panels, bubbles (assistant), dialogs (non-hero)
# Chamfer cut for hero surfaces only (dialogs, Home cards,
# composer): 8px cut + corner ticks, never a radius.
CHAMFER_PX = 8
# Phase D (D13): the frameless app shell's silhouette is PAINTED
# by AppShell (chamfered top-left + bottom-right, 6 px arcs on the
# other corners) — this token tracks the arc radius for the
# legacy QFrame#appShell rule, which currently has no widget.
RADIUS_WINDOW = 6   # the frameless app shell's arc radius
# LEGACY radius spellings (pre-v2, all 2px — the "every radius is
# 2px" defect). Removed from the QSS template in P1; kept here
# only as import aliases for unmigrated call sites outside P1
# scope. Do not use in new code.
RADIUS_DIALOG = 2    # LEGACY — use RADIUS_LG / CHAMFER_PX
RADIUS_CARD = 2      # LEGACY — use RADIUS_LG
RADIUS_BTN = 2       # LEGACY — use RADIUS_MD, or pill_radius()
RADIUS_INPUT = RADIUS_BTN  # LEGACY — use RADIUS_MD
RADIUS_SM_LEGACY = 2  # LEGACY spelling of the old 2px small radius
RADIUS_PILL_MIC = 28   # the hero mic (56px circle)
RADIUS_PILL_ICON = 21  # round icon buttons (42px circle)
RADIUS_CHIP = 2        # LEGACY — chips are pills: pill_radius()
RADIUS_PILL_SM = 2     # LEGACY — use RADIUS_SM
RADIUS_DOCK = 2        # LEGACY — the composer pill is pill_radius()


def pill_radius(height: float) -> int:
    """Half the height, the only correct pill radius (§3.3 rule 2).

    Qt does NOT clamp an oversized border-radius the way CSS
    does: a radius past half the smaller side renders SQUARE
    corners. A pill is therefore computed per widget at resize,
    never a magic number in a stylesheet.
    """
    return max(0, int(height) // 2)


def radius_for(designed: float, min_side: float) -> int:
    """A designed radius clamped to half the smaller side (§7 A3/A16a).

    At 200% scaling a designed radius can exceed half a small
    widget's side; without this clamp Qt renders it square.
    """
    return max(0, min(int(round(designed)), int(min_side) // 2))


def scaled_spacing(value: int, density: str = "comfortable") -> int:
    """A grid value under a density (§3.4): comfortable = as
    written; compact = each grid step x 0.75, rounded to the
    nearest grid value below (compact card padding 12px)."""
    if density == "compact":
        scaled = value * 0.75
        below = [g for g in SPACING_GRID if g <= scaled]
        return below[-1] if below else SPACING_XS
    if density != "comfortable":
        raise ValueError(f"unknown density {density!r}")
    return value


# DPI scale source of truth (§7 A3). One function, no stylesheet
# regex: geometry (spacing, radii, icon sizes, column widths,
# bubble caps) is derived from this scale, never from the sheet
# string. Accepts a QWidget (reads devicePixelRatioF()), a float
# DPR, or None (1.0 — the 100% baseline).
def dpi_scale(source=None) -> float:
    """Logical scale factor for a window/widget (1.0 at 100%)."""
    if source is None:
        return 1.0
    if isinstance(source, (int, float)):
        value = float(source)
        return value if value > 0 else 1.0
    getter = getattr(source, "devicePixelRatioF", None)
    if callable(getter):
        try:
            value = float(getter())
            return value if value > 0 else 1.0
        except Exception:  # noqa: BLE001 — no DPR, baseline
            return 1.0
    return 1.0


def scaled_px(px: float, scale: float) -> int:
    """A designed logical px value at a DPI scale, rounded."""
    return max(0, int(round(float(px) * float(scale))))


TYPE_DISPLAY = 28   # hero numbers, Home greeting, big figures (Orbitron 600)
TYPE_TITLE = 20        # page titles, dialog titles (Orbitron 600)
TYPE_SECTION = 16      # section headings, card titles (Sora 600)
TYPE_ROW = 16          # Screen 3 Activity: primary values inside rows, and section headings (Build 2: weight 600 separates a heading from a weight-400 row title; ladder rung 13 x 1.2 = 15.6, 0.4 off)
TYPE_CHAT_BODY = 15    # chat bubble body — the reading surface (Sora 400)
TYPE_CARD_TITLE = 13   # LEGACY — card titles are TYPE_SECTION (16) now; kept as an import alias for unmigrated call sites outside P1 scope
TYPE_BODY = 13
TYPE_CAPTION = 11.5    # muted captions / hints
TYPE_MICRO = 10.5      # timestamps, eyebrow microcopy

# Type-scale table (§3.2) for the Theme resolver: (size, face job).
# Face jobs — no exceptions: Orbitron = display/numbers only,
# Sora = all UI text, Share Tech Mono = data/timestamps/code only.
TYPE_SCALE = {
    "display": TYPE_DISPLAY,
    "title": TYPE_TITLE,
    "section": TYPE_SECTION,
    "chat_body": TYPE_CHAT_BODY,
    "body": TYPE_BODY,
    "caption": TYPE_CAPTION,
    "micro": TYPE_MICRO,
}
# One icon scale (§3.5): 16 inline/list, 20 buttons/nav/composer
# (default), 24 hero/empty-state/dialog severity. No other sizes.
ICON_SIZES = (16, 20, 24)
ICON_SIZE_INLINE = 16
ICON_SIZE_DEFAULT = 20
ICON_SIZE_HERO = 24

# Chrome palette (the app has one dark chrome; the per-user "themes"
# are orb accent palettes in visualizer.THEMES, applied to the orb and
# the ambient glow — QSS accents stay on these two house colours).
ACCENT = "#35D6FF"
ACCENT_2 = "#3D8BFF"
TEXT = "#E6FBFF"
TEXT_MUTED = "#B0C1CD"
# Command Deck (Phase B): TEXT_FAINT is the guide's neutral
# #7E9AA6. Every text-on-surface pair in every theme is pinned
# >= 4.5:1 by tests/test_commanddeck_phaseB.py (the old v5.51 F-4
# note measured against the retired surfaces).
TEXT_FAINT = "#7E9AA6"
TEXT_DISABLED = "rgba(230, 251, 255, 115)"  # TEXT at ~45%

# Sci-fi Home (2026-11-16): the ambient particle field is re-tinted
# into the Aura family — the orb's blue and the text's near-white —
# so the field reads as dust in the orb's lamplight, not a second
# light. (R, G, B) tuples mirroring ACCENT_2 and TEXT.
PARTICLE_AURA_BLUE = (61, 139, 255)
PARTICLE_AURA_PALE = (230, 251, 255)

# Elevation steps over the deep background (§3.1 — "Obsidian",
# 3 painted levels, monotonic: each step visibly lighter).
# L0 window, L1 resting card, L2 floating. The old SURFACE_1/2/3
# were INVERTED (SURFACE_2 #08131B darker than SURFACE_1
# #0C1D28 despite being the "higher" step); the v2 names fix
# that. New code uses SURFACE_L0/L1/L2 only.
SURFACE_L0 = "#04090E"  # window (== BG)
SURFACE_L1 = "#0C1E2B"  # resting card / assistant bubble / list row
SURFACE_L2 = "#132C3E"  # floating: dialogs, menus, tooltips, popovers
# Light theme (§3.1): same resolver, relabelled Light values.
LIGHT_SURFACE_L1 = "#FFFFFF"
LIGHT_SURFACE_L2 = "#EDF1F7"
# LEGACY surface spellings — see the header note. Their values
# are pinned by core/tokens_theme.py + the INV-11 proof and by
# the QSS template, which still spells ${SURFACE_1/2/3}; the
# QSS surface migration to L1/L2 is the named P9 follow-up.
# P9 verdict (2026-12-06): NOT deleted. Live consumers pin
# them — gui/style_sheet.py (~15 ${SURFACE_1/2/3} sites in the
# applied QSS template), gui/firstrun_g.py (SURFACE_1/2 in the
# coach-card sheet), gui/memory_web_3d_render.py +
# memory_web_canvas2d.py (SURFACE_3 brush), and the INV-11
# proof mirror core/tokens_outputs._remap (surface_1/2 pairs).
# Deleting the names breaks the applied sheet and the proof;
# the migration needs a core re-pin first (owner decision).
BG = "#04090E"
SURFACE_1 = "#0C1D28"  # LEGACY — dialogs were L2; use SURFACE_L2
SURFACE_2 = "#08131B"  # LEGACY — resting cards are L1; use SURFACE_L1
SURFACE_3 = "#122636"  # LEGACY — raised/selected is L2; use SURFACE_L2
# Code blocks stay dark on every theme: the pale-green code text
# (style_sheet QPlainTextEdit#codeText) reads only on a dark
# panel. On the dark themes this is the effective colour of the
# old 0.28-black wash over BG, so nothing changes there; on a
# light theme it keeps the panel dark instead of letting the
# wash go pale.
CODE_BG = "#0A0E13"
# Floating status strip (always-on-top bar): the same deep surface as
# mini_orb / visualizer_paint QColor(16, 19, 26, 235), at ~92% opacity.
# Flaw sweep 2026-11-16 (parent fix): this literal lived in
# gui/status_strip.py and failed test_no_new_colour_literals; it now
# lives here, in the token system, where the guard expects it.
STATUS_STRIP_BG = "rgba(16, 19, 26, 235)"

# Command Deck line roles (guide §5.2): cyan hairlines. BORDER_*
# stay white-alpha until Phase C, when HudPanel owns outlines.
LINE_SUBTLE = "rgba(53, 214, 255, 36)"  # cyan 14%
LINE_STRONG = "rgba(53, 214, 255, 102)"  # cyan 40% (guide range 30-45%)

# Hairlines (Phase C): BORDER_* spell the LINE_* roles — the
# white-alpha hairlines are retired. HudPanel owns outlines from
# here; these constants stay so existing ${BORDER} sites migrate
# with the value, and themed builds remap the cyan triplet.
BORDER_FAINT = LINE_SUBTLE
BORDER = LINE_SUBTLE
BORDER_STRONG = LINE_STRONG
BORDER_TOP = LINE_STRONG
# The resting cards' top hairline — the same value as BORDER_TOP
# today, but a token of its own so themed builds (build_stylesheet)
# can brighten the cards' top edge for the glass treatment without
# touching the dialogs that share BORDER_TOP.
CARD_TOP = BORDER_TOP

# Quiet glass for secondary actions — RETIRED in Phase C and
# DELETED from the v2 token module in P1 (§3.1): no glass, no
# pre-rendered tile. Import aliases with the same values live in
# gui/style.py ONLY, for unmigrated call sites outside P1 scope
# (onboarding_pages/widgets). New code must not use them.
# (GLASS / GLASS_HOVER / GLASS_PRESSED removed here.)

# Resting card fill — RETIRED in Phase C and DELETED from the v2
# token module in P1 (§3.1). Aliases live in gui/style.py ONLY.
# (CARD_GRADIENT / CARD_GRADIENT_INDIGO removed here.)

# Inputs are a well, not a slab: darker than the surface around them.
INPUT_BG = "rgba(0, 0, 0, 96)"
INPUT_BG_FOCUS = "rgba(53, 214, 255, 12)"
INPUT_BG_DISABLED = "rgba(0, 0, 0, 48)"
# Look-fix 2 (2026-11-24): the disabled input's border, as its own
# token so a light theme can resolve it to a visible dark hairline.
# The house value is the spelling the input rule used inline; the
# themed builds override it from the resolved theme (see
# _resolve_theme / build_stylesheet), so the house sheet is
# byte-identical and dark themes are unchanged.
INPUT_BORDER_DISABLED = "rgba(255, 255, 255, 10)"

# Selection is the accent at ~38% with white text, everywhere.
SELECTION_BG = "rgba(53, 214, 255, 96)"

# Scrollbar thumbs (Phase C, guide §8): cyan at 30% rest, 70% on
# hover; pressed holds the hover strength (no third value invented).
SCROLL_REST = "rgba(53, 214, 255, 76)"
SCROLL_HOVER = "rgba(53, 214, 255, 178)"
SCROLL_PRESSED = "rgba(53, 214, 255, 178)"

# Command Deck role colours (guide §5.2). Danger keeps its red
# identity across states; the text tint is the same role colour
# (6.4:1 on BG, pinned by the Phase B contrast test).
# Second-hue system (§3.8, D-SECOND-HUE): each role colour has
# exactly ONE job, enforced by the Theme resolver — violet =
# memory/learning only, amber = warning only, emerald = success
# only, danger = danger only. Never use DANGER for a neutral
# category (the "Built-in skills are red" defect).
AMBER = "#FFB020"
VIOLET = "#A78BFA"   # memory / learning only
WARNING = AMBER      # warning only (== AMBER)
OK = "#5CF2A8"
EMERALD = OK         # success only (== OK)
SUCCESS = OK
DANGER = "#FF5468"
DANGER_TEXT = "#FF5468"
NEUTRAL = "#7E9AA6"

# Phase 10b item 26a (2026-12-04): the literals below lived as
# bare hex in twelve gui files and failed
# test_no_new_colour_literals. Each moved here verbatim — same
# value, now a named token — and the use sites reference the
# token. Nothing renders differently; the guard's allowlist
# entry for this file registers the new literals (this file IS
# the token home, so literals belong here and nowhere else).

# Absolute ends — the two colours no theme ever remaps.
WHITE = "#FFFFFF"
BLACK = "#000000"

# Light chrome (Stage 0 features batch 5): the one light theme's
# palette, formerly spelled inline in style_theme.py's "Light"
# dict. The contrast pairs are pinned by
# tests/test_stage0f5.py::TestLightTheme (values unchanged).
LIGHT_ACCENT = "#1D6FE0"
LIGHT_ACCENT_2 = "#2563EB"
LIGHT_BG = "#F7F9FC"
LIGHT_SURFACE_2 = "#EDF1F7"
LIGHT_TEXT = "#101826"
LIGHT_TEXT_MUTED = "#4A5568"
LIGHT_TEXT_FAINT = "#5F6B7A"
# The pale-blue highlight wash — shared by Light and by the
# Home fallback theme (window_home_hud._resolved), which is the
# same wash on the same value.
HIGHLIGHT_PALE = "#E3F0FF"
# The fallback theme's accent_2 (window_home_hud._resolved):
# deliberately NOT ACCENT_2 — the last-resort theme predates the
# house cyan and keeps its own second accent.
FALLBACK_ACCENT_2 = "#64A2FF"

# Orb (UI Phase 1, ruling 2026-11-24): the teal orb wears
# measured colours regardless of the UI theme. The triple is
# (core, rim, body); the disconnected triple is the same shape
# in dim teal (never grey — the grey ball reads as dead).
ORB_TEAL_CORE = "#EFFFFF"
ORB_TEAL_RIM = "#52C5CC"
ORB_TEAL_BODY = "#227084"
ORB_TEAL_DIM_CORE = "#8CC8C8"
ORB_TEAL_DIM_MID = "#186073"
ORB_TEAL_DIM_EDGE = "#1B3F4A"
# Orb ERROR state triple (gui/orb_palette.py): a red triple, the
# only place red is an orb colour (red is danger only, §3.8).
ORB_ERROR_HI = "#FFBEBE"
ORB_ERROR_MID = "#F06E6E"
ORB_ERROR_EDGE = "#AA3746"
# Private-mode palette — a grey triple, so the orb's accents
# mute and the gold ring goes grey. All three channels equal
# (spread 0): the quiet is total, not a tint.
ORB_GREY_HI = "#A8A8A8"
ORB_GREY_MID = "#8C8C8C"
ORB_GREY_LO = "#6E6E6E"

# Contact avatar discs (window_pages_views): five muted tints,
# picked by hash of the contact name. A tuple, not five
# constants — the sites index it, never name one tint.
CONTACT_TINTS = ("#7C6AA8", "#5B8C7B", "#8C6B4A", "#5B7A9C", "#9C5B74")
# The ink for a selected row's event line (window_pages_views):
# a dark teal that reads on the faint accent selection tint.
SELECTED_INK = "#06222B"

# Home ambient background (UI Phase 1, ruling 2026-11-24):
# the shell fill shifts to the reference's ambient background
# while the Home page is active — teal-black on a dark theme,
# a light teal tint on a light theme, each with its vignette.
HOME_AMBIENT_FILL = "#0D161B"
HOME_AMBIENT_VIGNETTE = "#0F2027"
HOME_AMBIENT_FILL_LIGHT = "#E9F3F3"
HOME_AMBIENT_VIGNETTE_LIGHT = "#C9DCDC"

# Hands-free mode (high-contrast simplified Home): the toggle's
# checked blue and the big buttons' pressed wash.
HANDS_FREE_CHECKED = "#0033CC"
HANDS_FREE_PRESSED = "#D6E4FF"

# Command Deck (Phase B): primary actions are a solid cyan outline
# with a cyan wash on hover — no gradients on buttons. The wash
# spellings use the accent triplet, so themed builds rewrite them
# per theme via _remap_colors (like every other accent-alpha value).
PRIMARY_WASH = "rgba(53, 214, 255, 28)"
PRIMARY_WASH_PRESSED = "rgba(53, 214, 255, 48)"
# The pale rim around the brand mark — the soft-glow stand-in.
PRIMARY_RIM = "rgba(255, 255, 255, 90)"

# The one focus language (see the header): a 1px accent ring. A
# token of its own so a theme can thicken the ring — the Contrast
# theme uses 2px — without touching the template. The substituted
# value is exactly what the focus rules spelled out before.
FOCUS_BORDER = "1px solid #35D6FF"

# B-R1-7r (2026-11-09): the body face is Sora — the variable font
# (wght 100–800, single file) from the google/fonts repo (OFL 1.1,
# licence in gui/assets/fonts/OFL-Sora.txt). One file covers every
# weight the UI uses (400/500/600/700); a surface that asks for a
# weight outside the axis gets Qt's nearest-weight match, honestly
# — never a silent swap to another family. B-R1-7's Rajdhani
# (Regular/Medium/SemiBold/Bold) is REMOVED in this batch: the
# owner picked Sora ("whatever brings us close to scifi") over the
# Hindi-first Rajdhani pick, which had no recorded justification.
_FONT_FILES = (
    "Sora-Variable.ttf",
)
# B-R1-7: one bundled DISPLAY face for headline/title elements
# only — Orbitron, the variable font (wght 400–900, single file)
# from the google/fonts repo; SIL OFL 1.1, licence in
# gui/assets/fonts/OFL-Orbitron.txt. Body text is Sora (B-R1-7r); the
# display stack below is substituted into the headline selectors
# (brandName / pageTitle / stateLabel / paletteInput) in _QSS.
# Orbitron replaces Space Grotesk (v5.51 F-2) and Chakra Petch
# (Command Deck HUD face) as the display face; both files are
# removed in the same batch — one stack, no dead weight.
DISPLAY_FAMILY = "Orbitron"
# B-R1-7: HUD words are Orbitron first — the display face IS the
# HUD face now (the futuristic face the HUD wants) —
# falling back to the system faces, so the stack renders correctly
# before the OFL files are supplied (they are bundled by this
# batch; the fallbacks stay for machines without the bundle).
DISPLAY_FONT_STACK = (
    "'Orbitron', "
    "'Segoe UI Variable', 'Segoe UI', sans-serif"
)
# Numbers and micro-labels: Share Tech Mono first, then the
# platform mono fallbacks (Cascadia, then Consolas).

def first_font_family(stack: str) -> str:
    """First family of a QSS font stack, unquoted.

    The stacks above are single QSS strings ("'Chakra Petch',
    'Space Grotesk', ..."), so stack[0] is a quote character, not
    a family — QFont(stack[0]) builds an empty family and Qt
    falls back to a symbol font (found by the Phase C renders:
    the panel eyebrow rendered as outline glyphs). Callers that
    need a QFont use this, never stack[0].
    """
    return stack.split(",", 1)[0].strip().strip("'\"")
MONO_FONT_STACK = (
    "'Share Tech Mono', 'Cascadia Code', 'Cascadia Mono', "
    "'Consolas', monospace"
)
_DISPLAY_FONT_FILES = (
    "Orbitron-Variable.ttf",
)
# B-R1-7: the HUD face IS the display face now (Orbitron), so this
# list is empty by design — kept (not deleted) so the loader loop
# in gui/style.py keeps its four-list shape and a future HUD-only
# face has somewhere to land.
_HUD_FONT_FILES = ()
_MONO_FONT_FILES = (
    "ShareTechMono-Regular.ttf",
)


def _combo_arrow_path() -> str:
    """Absolute path to the combo-box down chevron (gui/assets/).

    Run #29: the combo showed no arrow — styling ::drop-down
    without a ::down-arrow image leaves the arrow to the style,
    which draws nothing visible on this dark theme. The sheet
    references it as ${COMBO_ARROW}. Frozen-aware (same rule as
    gui/style._gui_assets_dir): next to this file in source runs,
    inside the PyInstaller _internal tree when frozen.
    """
    import sys
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            if sys.platform == "darwin":
                base = os.path.join(meipass, "_internal", "gui",
                                    "assets")
            else:
                base = os.path.join(meipass, "gui", "assets")
            return os.path.join(base, "combo_arrow_down.svg")
    return os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "assets",
        "combo_arrow_down.svg")


COMBO_ARROW = _combo_arrow_path()
