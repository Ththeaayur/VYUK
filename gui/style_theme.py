"""Accent themes + stylesheet builder (split from gui/style.py, GUI split #6).

Accent themes (THEMES), theme derivation/resolution, colour remapping,
font scaling, density, and build_stylesheet().
"""

import colorsys
import math
import re

from .style_sheet import PREMIUM_STYLE, _QSS, _TOKENS
from .style_tokens import (
    ACCENT,
    ACCENT_2,
    BG,
    HIGHLIGHT_PALE,
    INPUT_BG,
    INPUT_BG_DISABLED,
    INPUT_BORDER_DISABLED,
    LIGHT_ACCENT,
    LIGHT_ACCENT_2,
    LIGHT_BG,
    LIGHT_SURFACE_2,
    LIGHT_SURFACE_L1,
    LIGHT_SURFACE_L2,
    LIGHT_TEXT,
    LIGHT_TEXT_FAINT,
    LIGHT_TEXT_MUTED,
    SURFACE_1,
    SURFACE_2,
    SURFACE_L1,
    SURFACE_L2,
    TEXT,
    TEXT_FAINT,
    TEXT_MUTED,
    WHITE,
)

# ------------------------------------------------------------- accent themes
# PREMIUM_STYLE above is the house sheet (the Indigo Teal palette),
# generated once — it is what every existing caller applies, and it
# does not change. build_stylesheet() layers three things on top of
# that same sheet:
#
#   * Accent themes. A theme is a small dict of hex colours. The
#     house sheet spells the accent family in a handful of known
#     ways — the two accent hexes, their rgb triplets at many
#     alphas, and the hand-tuned hover / pressed / pale / disabled
#     derivatives — so a themed build rewrites exactly those
#     spellings, in a single pass, and nothing else can drift.
#   * The glass card treatment: themed builds brighten the cards'
#     top hairline (CARD_TOP) and give the card gradients a soft
#     top sheen — white-alpha layering, the QSS stand-in for an
#     inner glow (Qt has no box-shadow), so it follows every
#     palette, Mono included.
#   * font_scale and density: pure value transforms on the
#     generated sheet — one multiplies every font-size value, the
#     other every padding value — so they provably touch nothing
#     else. At their defaults (and with no theme) build_stylesheet()
#     returns PREMIUM_STYLE itself, byte for byte.

# The house spellings a themed build rewrites.
_HOUSE_ACCENT_HOVER = "#5DDEFF"
_HOUSE_ACCENT_2_HOVER = "#64A2FF"
_HOUSE_ACCENT_PRESSED = "#2FBCE0"
_HOUSE_ACCENT_2_PRESSED = "#367AE0"
_HOUSE_PALE = "#E6FBFF"  # the result-card title tint
_HOUSE_DISABLED_A = "#185B6E"
_HOUSE_DISABLED_B = "#1B3D6E"

# Glass treatment (themed builds only): a brighter top hairline and
# a sheen that catches the top of the card, then falls away.
_GLASS_CARD_TOP = "rgba(255, 255, 255, 88)"
_GLASS_CARD_GRADIENT = (
    "qlineargradient(x1:0, y1:0, x2:0, y2:1, "
    "stop:0 rgba(255, 255, 255, 40), stop:0.10 rgba(255, 255, 255, 16), "
    "stop:1 rgba(255, 255, 255, 10))"
)
_GLASS_CARD_GRADIENT_INDIGO = (
    "qlineargradient(x1:0, y1:0, x2:0, y2:1, "
    "stop:0 rgba(53, 214, 255, 64), stop:0.10 rgba(53, 214, 255, 30), "
    "stop:1 rgba(53, 214, 255, 18))"
)

_DENSITY_FACTORS = {"comfortable": 1.0, "compact": 0.75}

# Theme dicts: "accent" / "accent_2" / "highlight" are the core
# (the orb themes' mid / edge / hi); hover, pressed and disabled
# derivatives are derived when a theme does not state them, and a
# theme may also override chrome tokens (bg / surface_1 /
# surface_2 / text / text_muted / text_faint) and the focus ring
# (focus_border).
THEMES: dict[str, dict] = {
    # The four orb palettes from visualizer.THEMES, as full themes.
    "Cyan": {"accent": "#35D6FF", "accent_2": "#3D8BFF",
              "highlight": "#E6FBFF"},
    "Sunset": {"accent": "#FF9A7A", "accent_2": "#FF7EB6",
               "highlight": "#FFE8D6"},
    "Violet": {"accent": "#A78BFA", "accent_2": "#7C8CFF",
               "highlight": "#EFE9FF"},
    # visualizer.THEMES' "Mono" palette, kept verbatim (its grays
    # carry a blue cast, so it lives under its own name — the
    # "Mono" below is the pure-grayscale theme).
    "Graphite": {"accent": "#C9CED6", "accent_2": "#8A919C",
                 "highlight": "#FFFFFF"},
    # New in v5.16: aurora teal-green into violet.
    "Aurora": {"accent": "#3DDAB4", "accent_2": "#8B7CFF",
               "highlight": "#D9FFF2"},
    # New in v5.16: warm amber into copper.
    "Ember": {"accent": "#FFAB5E", "accent_2": "#E2703A",
              "highlight": "#FFE9D2"},
    # New in v5.16: pure grayscale chrome, white accent — every
    # accent value is R == G == B, stated explicitly so the
    # derivatives stay neutral too.
    "Mono": {"accent": "#FFFFFF", "accent_2": "#C4C4C4",
             "highlight": "#FFFFFF",
             "accent_hover": "#FFFFFF", "accent_2_hover": "#D8D8D8",
             "accent_pressed": "#D9D9D9",
             "accent_2_pressed": "#A8A8A8"},
    # New in v5.16: rose pink into rose-gold.
    "Rose": {"accent": "#FB9DBD", "accent_2": "#E8B08D",
             "highlight": "#FFE3EE"},
    # High-contrast (v5.16): near-black chrome, full-strength
    # text, a bright yellow accent and a thickened focus ring.
    "Contrast": {"accent": "#FFE600", "accent_2": "#FFFFFF",
                 "highlight": "#FFF9C4",
                 "bg": "#000000", "surface_1": "#0A0A0A",
                 "surface_2": "#141414",
                 "text": "#FFFFFF", "text_muted": "#E8E8E8",
                 "text_faint": "#CFCFCF",
                 "focus_border": "2px solid #FFE600"},
    # Command Deck (Phase B): the cyan role's siblings.
    "Amber": {"accent": "#FFB020", "accent_2": "#FF6A00",
              "highlight": "#FFF1D6"},
    "Crimson": {"accent": "#FF5468", "accent_2": "#FD465A",
                "highlight": "#FFE3E6"},
    # Light (Stage 0 features batch 5): the one light chrome. The
    # accent is a deepened Aura blue (the dark themes' cyan cannot
    # read on white); accent_2 is deepened further so it still
    # passes 4.5:1 as text (privacyTitle / card titles use it as
    # a text colour: LIGHT_ACCENT_2 is 4.90 on the bg, 5.17 on white).
    # Every text-on-surface pair is >= 4.5:1 by computation
    # (text 16.86, muted 7.14, faint 5.14 on the bg; accent as
    # text 4.52, brand mark BG-on-accent 4.52, solid-accent
    # selection with white text 4.77).
    # Phase 10b item 26a: the palette lives in style_tokens now —
    # same values, named.
    "Light": {"accent": LIGHT_ACCENT, "accent_2": LIGHT_ACCENT_2,
              "highlight": HIGHLIGHT_PALE,
              "bg": LIGHT_BG, "surface_1": WHITE,
              "surface_2": LIGHT_SURFACE_2,
              "text": LIGHT_TEXT, "text_muted": LIGHT_TEXT_MUTED,
              "text_faint": LIGHT_TEXT_FAINT},
}

# White-alpha washes (hover / press feedback, hairlines, the
# sidebar tint): on a light theme they are remapped to the text
# colour at the same alpha by _remap_colors (and by the proof's
# re-implementation in core/tokens_outputs._remap).
_WHITE_WASH_RE = re.compile(
    r"rgba\(255, 255, 255, ([0-9]*\.?[0-9]+)\)")

_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_FOCUS_BORDER_RE = re.compile(r"^[1-4]px solid #[0-9A-Fa-f]{6}$")
_THEME_COLOUR_KEYS = frozenset({
    "accent", "accent_2", "highlight", "accent_hover",
    "accent_2_hover", "accent_pressed", "accent_2_pressed",
    "disabled_a", "disabled_b", "bg", "surface_1", "surface_2",
    "text", "text_muted", "text_faint",
})
FONT_SCALE_MIN = 0.5
FONT_SCALE_MAX = 2.5


def validate_theme_dict(theme) -> dict:
    if not isinstance(theme, dict) \
            or "accent" not in theme or "accent_2" not in theme:
        raise ValueError(
            "theme must be a THEMES name or a theme dict with "
            "accent and accent_2 (see derive_theme())")
    for key, value in theme.items():
        if key == "name":
            if not isinstance(value, str) or len(value) > 80:
                raise ValueError("theme name must be a short string")
        elif key == "focus_border":
            if value is not None and (
                    not isinstance(value, str)
                    or not _FOCUS_BORDER_RE.match(value)):
                raise ValueError(
                    "focus_border must look like '1px solid #RRGGBB'")
        elif key in _THEME_COLOUR_KEYS:
            if not isinstance(value, str) or not _HEX_RE.match(value):
                raise ValueError(f"theme {key} must be a #RRGGBB colour")
        else:
            raise ValueError(f"unknown theme key {key!r}")
    return theme


def validate_font_scale(font_scale) -> float:
    if isinstance(font_scale, bool):
        raise ValueError(
            f"font_scale must be a number, got {font_scale!r}")
    try:
        scale = float(font_scale)
    except (TypeError, ValueError):
        raise ValueError(
            f"font_scale must be a number, got {font_scale!r}"
        ) from None
    if not math.isfinite(scale) \
            or not FONT_SCALE_MIN <= scale <= FONT_SCALE_MAX:
        raise ValueError(
            f"font_scale must be from {FONT_SCALE_MIN} to "
            f"{FONT_SCALE_MAX}, got {scale}")
    return scale


def _hex_rgb(value: str) -> tuple[int, int, int]:
    return (int(value[1:3], 16), int(value[3:5], 16),
            int(value[5:7], 16))


def _rgb_hex(r: float, g: float, b: float) -> str:
    def clamp(v: float) -> int:
        return max(0, min(255, int(round(v))))
    return "#{:02X}{:02X}{:02X}".format(clamp(r), clamp(g), clamp(b))


def _mix(hex_a: str, hex_b: str, frac_b: float) -> str:
    """hex_a moved frac_b of the way toward hex_b."""
    a = _hex_rgb(hex_a)
    b = _hex_rgb(hex_b)
    return _rgb_hex(*(a[i] + (b[i] - a[i]) * frac_b for i in range(3)))


def _triplet(hex_color: str) -> str:
    return "{}, {}, {}".format(*_hex_rgb(hex_color))


def derive_theme(accent_hex):
    """Build a complete theme dict from a single accent colour.

    The relationships mirror the built-in themes: accent_2 is the
    hue complement (rotated 180 degrees, same lightness and
    saturation) and highlight is a pale tint of the accent; hover /
    pressed / disabled derivatives are filled in by the resolver
    when the dict is used. Returns None for anything that is not a
    strict #RRGGBB string — garbage in, None out, never a
    half-built theme.
    """
    if not isinstance(accent_hex, str):
        return None
    candidate = accent_hex.strip()
    if not _HEX_RE.match(candidate):
        return None
    accent = candidate.upper()
    r, g, b = (v / 255.0 for v in _hex_rgb(accent))
    hue, lightness, saturation = colorsys.rgb_to_hls(r, g, b)
    r2, g2, b2 = colorsys.hls_to_rgb((hue + 0.5) % 1.0, lightness,
                                     saturation)
    return {
        "accent": accent,
        "accent_2": _rgb_hex(r2 * 255, g2 * 255, b2 * 255),
        "highlight": _mix(accent, "#FFFFFF", 0.78),
    }


def _luminance(hex_color: str) -> float:
    """Relative luminance (0..1) of a #RRGGBB colour."""
    def channel(v: int) -> float:
        c = v / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = _hex_rgb(hex_color)
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def _resolve_theme(theme: dict) -> dict:
    """Fill a theme dict out to every spelling a build rewrites."""
    accent = theme["accent"]
    accent_2 = theme["accent_2"]
    bg = theme.get("bg", BG)
    text = theme.get("text", TEXT)
    surface_2 = theme.get("surface_2", SURFACE_2)
    # Light chrome (bg luminance > 0.5) needs two token values
    # the dark themes never did: a solid selection background
    # (the accent wash at 38% over a light surface is too pale
    # for the white selection text — white on solid LIGHT_ACCENT is
    # 4.77:1) and a disabled-text colour that follows the theme
    # text (the house near-white at 45% would vanish on light).
    # Look-fix 2 (2026-11-24): the input wells need the same
    # treatment — the house black-at-38% well is a mid-grey slab
    # on light (measured 148–154), so on light the well follows
    # the theme surface_2, the disabled well sits halfway between
    # surface_2 and the bg, and the disabled border follows the
    # theme text at a visible alpha (the house white-at-10 border
    # is invisible on light). Dark themes keep the house values.
    # Mirrors core/tokens_theme.build_python_tokens exactly — the
    # INV-11 proof compares the two resolvers key by key.
    light = _luminance(bg) > 0.5
    # Tier 8 0i: on light chrome the 20%-toward-white hover wash
    # measures 3.22-3.44:1 against the light bg (below the 4.5:1
    # floor the tests pin), and the pale highlight tint (#E3F0FF)
    # is 1.10:1 — invisible on near-white. Derive both darker on
    # light instead: hover 12% toward black (the same step the
    # pressed derivation already uses, and
    # test_pressed_derivation_is_012 pins), highlight the accent
    # darkened 10% (#1A64CA on Light, 5.35:1 vs the bg). The raw
    # dicts are untouched (Light's #E3F0FF stays pinned by
    # test_light_palette_exact — it is decorative for Light now);
    # only the RESOLVED tokens change, and only on light: every
    # other theme keeps the house derivation. Mirrors
    # core/tokens_theme.build_python_tokens exactly — the INV-11
    # proof compares the two resolvers key by key.
    return {
        "accent": accent,
        "accent_2": accent_2,
        # P1 v2 levels (§3.1): monotonic L0/L1/L2. Light themes
        # take the Light L-values; dark themes the house ones.
        # Extra keys beyond RESOLVED_KEYS are ignored by the
        # INV-11 proof (it compares only RESOLVED_KEYS), so
        # adding them cannot break the byte-identity proof.
        "surface_l0": bg,
        "surface_l1": (
            LIGHT_SURFACE_L1 if light else SURFACE_L1),
        "surface_l2": (
            LIGHT_SURFACE_L2 if light else SURFACE_L2),
        "accent_hover": theme.get("accent_hover")
        or (_mix(accent, "#000000", 0.12) if light
            else _mix(accent, "#FFFFFF", 0.20)),
        "accent_2_hover": theme.get("accent_2_hover")
        or (_mix(accent_2, "#000000", 0.12) if light
            else _mix(accent_2, "#FFFFFF", 0.20)),
        "accent_pressed": theme.get("accent_pressed")
        # Contrast floor: pressed gradients carry BG-coloured button
        # text, which must stay >= 4.5:1. At 0.18 the derived pressed
        # B-ends of Graphite / Aurora / Ember measured 4.31 / 4.20 /
        # 4.30 (below the floor); at 0.12 the worst themed pressed
        # end is 4.72. The pressed step still reads darker than rest.
        or _mix(accent, "#000000", 0.12),
        "accent_2_pressed": theme.get("accent_2_pressed")
        or _mix(accent_2, "#000000", 0.12),
        "highlight": (
            _mix(accent, "#000000", 0.10) if light
            else theme.get("highlight")
            or _mix(accent, "#FFFFFF", 0.78)),
        "disabled_a": theme.get("disabled_a")
        or _mix(accent, BG, 0.60),
        "disabled_b": theme.get("disabled_b")
        or _mix(accent_2, BG, 0.60),
        "bg": bg,
        "surface_1": theme.get("surface_1", SURFACE_1),
        "surface_2": surface_2,
        "text": text,
        "text_muted": theme.get("text_muted", TEXT_MUTED),
        "text_faint": theme.get("text_faint", TEXT_FAINT),
        "focus_border": theme.get("focus_border"),
        "selection_bg": (
            accent if light
            else "rgba({}, 96)".format(_triplet(accent))
        ),
        "text_disabled": (
            "rgba({}, 115)".format(_triplet(text)) if light
            else "rgba({}, 115)".format(_triplet(TEXT))
        ),
        "input_bg": (
            surface_2 if light else INPUT_BG
        ),
        "input_bg_disabled": (
            _mix(surface_2, bg, 0.5) if light
            else INPUT_BG_DISABLED
        ),
        "input_border_disabled": (
            "rgba({}, 32)".format(_triplet(text)) if light
            else INPUT_BORDER_DISABLED
        ),
    }


def _remap_colors(sheet: str, resolved: dict) -> str:
    """Rewrite the house colour spellings to the theme's, once.

    DEPRECATED (P1, §3.8): theming-as-regex is the pre-v2 path.
    The v2 path resolves a ``gui.theme.Theme`` first and
    substitutes its tokens; this function survives ONLY because
    core/tokens_outputs.py mirrors it for the INV-11 proof and
    existing themed builds must stay byte-identical. New code
    must not call it; deletion is a named P9 follow-up once the
    QSS is fully tokenised and core's mirror is updated.

    Single-pass alternation: a replacement is never rescanned, so a
    theme colour that equals another house spelling (Violet's
    accent_2 is the house accent) lands exactly where intended.
    """
    pairs = [
        (ACCENT, resolved["accent"]),
        (ACCENT_2, resolved["accent_2"]),
        (_HOUSE_ACCENT_HOVER, resolved["accent_hover"]),
        (_HOUSE_ACCENT_2_HOVER, resolved["accent_2_hover"]),
        (_HOUSE_ACCENT_PRESSED, resolved["accent_pressed"]),
        (_HOUSE_ACCENT_2_PRESSED, resolved["accent_2_pressed"]),
        # No (_HOUSE_PALE, resolved["highlight"]) pair: _HOUSE_PALE
        # is the same spelling as TEXT (#E6FBFF), so the TEXT pair
        # below overwrote it in the mapping dict anyway — the pair
        # was dead, and its highlight remap never applied.
        (_HOUSE_DISABLED_A, resolved["disabled_a"]),
        (_HOUSE_DISABLED_B, resolved["disabled_b"]),
        (BG, resolved["bg"]),
        (SURFACE_1, resolved["surface_1"]),
        (SURFACE_2, resolved["surface_2"]),
        (TEXT, resolved["text"]),
        (TEXT_MUTED, resolved["text_muted"]),
        (TEXT_FAINT, resolved["text_faint"]),
        (_triplet(ACCENT), _triplet(resolved["accent"])),
        (_triplet(ACCENT_2), _triplet(resolved["accent_2"])),
        (_triplet(TEXT), _triplet(resolved["text"])),
    ]
    mapping = {old: new for old, new in pairs if old != new}
    if mapping:
        pattern = re.compile("|".join(
            re.escape(old) for old in
            sorted(mapping, key=len, reverse=True)))
        sheet = pattern.sub(lambda m: mapping[m.group(0)], sheet)
    # Light chrome: the white-alpha washes the sheet uses for
    # hover / press feedback, hairlines and the sidebar tint
    # vanish on a light background, so the feedback and the
    # sidebar/window distinction go with them. Remap each wash
    # to the theme text colour at the same alpha — the same
    # strength, as a dark wash. Dark themes are untouched.
    # Mirrored in core/tokens_outputs._remap (the proof's
    # re-implementation); keep the two in step.
    if _luminance(resolved["bg"]) > 0.5:
        r, g, b = _hex_rgb(resolved["text"])
        sheet = _WHITE_WASH_RE.sub(
            lambda m: "rgba({}, {}, {}, {})".format(
                r, g, b, m.group(1)), sheet)
    return sheet


def _format_px(value: float) -> str:
    rounded = round(value, 1)
    if rounded == int(rounded):
        return str(int(rounded))
    return f"{rounded:.1f}"


_FONT_SIZE_RE = re.compile(r"(font-size:\s*)(\d+(?:\.\d+)?)(px)")
_PADDING_RE = re.compile(r"(padding:\s*)([^;}]+)")
_PX_RE = re.compile(r"(\d+(?:\.\d+)?)px")


def _scale_fonts(sheet: str, scale: float) -> str:
    """DEPRECATED (P1, §3.8): font scale is a token multiplier
    applied BEFORE substitution in the v2 path
    (``gui.theme.resolve_theme`` scales TYPE_* tokens). Kept
    because test_audit2s1 pins the name and w9_wiring_theme
    calls it; build_stylesheet below still uses it for the
    legacy literal font-sizes in _QSS until the sheet is fully
    tokenised (P9 follow-up)."""
    def repl(m: re.Match) -> str:
        return (m.group(1)
                + _format_px(float(m.group(2)) * scale)
                + m.group(3))
    return _FONT_SIZE_RE.sub(repl, sheet)


def _apply_density(sheet: str, factor: float) -> str:
    """DEPRECATED (P1, §3.4): density is a grid multiplier
    applied BEFORE substitution in the v2 path
    (``style_tokens.scaled_spacing``). Kept for the same legacy
    reasons as _scale_fonts; see its note."""
    def repl(m: re.Match) -> str:
        scaled = _PX_RE.sub(
            lambda n: _format_px(float(n.group(1)) * factor) + "px",
            m.group(2))
        return m.group(1) + scaled
    return _PADDING_RE.sub(repl, sheet)


def _build_from_theme(theme) -> str:
    """Render the sheet from a resolved ``gui.theme.Theme``.

    Token multipliers (font scale on TYPE_*, density on
    SPACING_*) were applied BEFORE substitution, inside
    ``gui.theme.resolve_theme`` — this function substitutes the
    Theme's tokens into _QSS once and then applies the legacy
    colour remap for the literal accent spellings the template
    still carries (rgba triplets etc.). It does NOT run the
    regex font/padding passes: at font_scale 1.0 / comfortable
    density the result is byte-identical to the legacy build
    for the same theme name (proven by the P1 test); at other
    scales it intentionally scales type tokens only, per §3.8.
    """
    tokens = dict(_TOKENS)
    theme_tokens = theme.tokens()
    for key, value in theme_tokens.items():
        if key.startswith("TYPE_"):
            tokens[key] = _format_px(float(value))
        elif key.startswith("SPACING_"):
            tokens[key] = str(int(value))
        else:
            tokens[key] = value
    # The template still spells a few legacy tokens; keep them
    # from the resolved theme so a Light Theme renders every
    # token (no unmapped surfaces, §8 P1 exit).
    tokens["TYPE_CARD_TITLE"] = _format_px(
        float(theme_tokens.get("TYPE_SECTION", 16)))
    # The QSS still spells the legacy raised surface in hover
    # rules; on LIGHT themes the Theme path maps it to the L2
    # level (the Light L2 — the one unmapped-surface fix the
    # Theme path can make without touching the INV-11-pinned
    # legacy build). On Dark it stays the house value, so the
    # Theme path stays byte-identical to the legacy build.
    if theme.is_light():
        tokens["SURFACE_3"] = theme.surface_l2
    resolved_pre = _resolve_theme({
        "accent": theme.accent_hex,
        "accent_2": theme.accent_2,
        "highlight": theme.highlight,
        "bg": theme.bg,
        "surface_1": theme.surface_1,
        "surface_2": theme.surface_2,
        "text": theme.text,
        "text_muted": theme.text_muted,
        "text_faint": theme.text_faint,
        "focus_border": theme.focus_border,
    })
    # Input wells / selection / disabled text follow the resolved
    # theme (mirrors the legacy build — Light needs the surface
    # well, not the house black well).
    if resolved_pre["focus_border"]:
        tokens["FOCUS_BORDER"] = resolved_pre["focus_border"]
    tokens["SELECTION_BG"] = resolved_pre["selection_bg"]
    tokens["TEXT_DISABLED"] = resolved_pre["text_disabled"]
    tokens["INPUT_BG"] = resolved_pre["input_bg"]
    tokens["INPUT_BG_DISABLED"] = resolved_pre["input_bg_disabled"]
    tokens["INPUT_BORDER_DISABLED"] = resolved_pre["input_border_disabled"]
    sheet = _QSS.substitute(tokens)
    resolved = resolved_pre
    return _remap_colors(sheet, resolved)


def build_stylesheet(theme=None, font_scale: float = 1.0,
                     density: str = "comfortable") -> str:
    """The premium stylesheet, optionally themed / scaled.

    theme: None (the house sheet), a THEMES name, a theme dict
    as returned by derive_theme(), or a ``gui.theme.Theme``
    (the v2 resolve-once object — its font_scale/density are
    already applied to its tokens, so font_scale/density
    arguments must be the defaults when a Theme is passed).
    A themed build recolours the accent family. (Phase C: the old
    glass card treatment is retired — card rules are solid
    surfaces, so themed builds carry the glass keys but no rule
    uses them.)
    font_scale multiplies every font-size value (1.0 = as designed;
    the Settings choices are 1.0 / 1.15 / 1.3 / 1.5, and older
    stored values 0.9 / 1.1 / 1.2 stay valid). density is
    "comfortable" (as designed) or "compact" (padding x 0.75).

    With no theme, font_scale 1.0 and comfortable density this
    returns PREMIUM_STYLE itself — the exact string existing
    callers already apply. Unknown theme names, non-numeric or
    non-positive font_scale, and unknown density values raise
    ValueError.
    """
    scale = validate_font_scale(font_scale)
    if density not in _DENSITY_FACTORS:
        raise ValueError(
            f"density must be one of {sorted(_DENSITY_FACTORS)}, "
            f"got {density!r}")

    # v2 path: a resolved Theme carries its own scale/density.
    if hasattr(theme, "tokens") and hasattr(theme, "accent_hex"):
        if scale != 1.0 or density != "comfortable":
            raise ValueError(
                "a Theme already carries font_scale/density — "
                "resolve it with gui.theme.resolve_theme() instead "
                "of passing scale/density here")
        return _build_from_theme(theme)

    resolved = None
    if theme is not None:
        if isinstance(theme, str):
            if theme not in THEMES:
                raise ValueError(
                    f"unknown theme {theme!r}; "
                    f"choose from {sorted(THEMES)}")
            theme = THEMES[theme]
        resolved = _resolve_theme(validate_theme_dict(theme))

    if resolved is None and scale == 1.0 and density == "comfortable":
        return PREMIUM_STYLE

    if resolved is None:
        sheet = PREMIUM_STYLE
    else:
        tokens = dict(_TOKENS)
        tokens["CARD_GRADIENT"] = _GLASS_CARD_GRADIENT
        tokens["CARD_GRADIENT_INDIGO"] = _GLASS_CARD_GRADIENT_INDIGO
        tokens["CARD_TOP"] = _GLASS_CARD_TOP
        if resolved["focus_border"]:
            tokens["FOCUS_BORDER"] = resolved["focus_border"]
        # Selection and disabled text follow the resolved theme
        # (light themes need a solid selection and a dark
        # disabled tint — see _resolve_theme).
        tokens["SELECTION_BG"] = resolved["selection_bg"]
        tokens["TEXT_DISABLED"] = resolved["text_disabled"]
        # Look-fix 2 (2026-11-24): the input wells follow the
        # resolved theme the same way — the house black well is a
        # mid-grey slab on light, and the house white-at-10
        # disabled border is invisible there. Mirrors
        # core/tokens_outputs.generate_stylesheet.
        tokens["INPUT_BG"] = resolved["input_bg"]
        tokens["INPUT_BG_DISABLED"] = resolved["input_bg_disabled"]
        tokens["INPUT_BORDER_DISABLED"] = resolved["input_border_disabled"]
        sheet = _remap_colors(_QSS.substitute(tokens), resolved)

    if scale != 1.0:
        sheet = _scale_fonts(sheet, scale)
    factor = _DENSITY_FACTORS[density]
    if factor != 1.0:
        sheet = _apply_density(sheet, factor)
    return sheet
