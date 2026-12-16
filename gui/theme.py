"""Design System v2 — the resolved Theme object (P1, §3.8).

Theme as DATA, not string surgery. One ``Theme`` dataclass holds
every token a surface needs — chrome, surfaces (the monotonic
L0/L1/L2 levels, §3.1), type sizes (already font-scaled), spacing
(already density-scaled), role colours (§3.8 second hues), and the
orb triple's source accent. ``build_stylesheet(theme)`` renders
the sheet from a resolved Theme in one substitution pass; the
legacy regex passes in ``gui/style_theme.py`` (``_remap_colors``,
``_scale_fonts``, ``_apply_density``) are kept ONLY as deprecated
compatibility shims for ``core/tokens_outputs`` / ``w9_wiring``
callers and are not used by the new path — deleting them outright
is a named P9 follow-up (they are pinned by test_audit2s1 and
mirrored in core/tokens_outputs.py).

Modes: Dark (house, Cyan accent), Light (first-class, §D-LIGHT),
System (follows the OS, Qt 6.5+ styleHints with a Windows
registry fallback, live — no restart). The 12 named accent themes
are accent CHOICES inside Dark/Light, not separate "themes": the
picker shows Dark/Light/System first, then a named accent row
(name + swatch + selected ring). No nameless swatches.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .style_theme import (
    _luminance, _mix, _resolve_theme, _triplet, THEMES,
    validate_font_scale, validate_theme_dict,
)
from .style_tokens import (
    ACCENT,
    ACCENT_2,
    AMBER,
    BG,
    BLACK,
    CODE_BG,
    DANGER,
    FOCUS_BORDER,
    INPUT_BG,
    LIGHT_ACCENT,
    LIGHT_ACCENT_2,
    LIGHT_BG,
    LIGHT_SURFACE_L1,
    LIGHT_SURFACE_L2,
    LIGHT_TEXT,
    LIGHT_TEXT_FAINT,
    LIGHT_TEXT_MUTED,
    LINE_STRONG,
    LINE_SUBTLE,
    OK,
    SELECTION_BG,
    STATUS_STRIP_BG,
    SURFACE_1,
    SURFACE_2,
    SURFACE_L0,
    SURFACE_L1,
    SURFACE_L2,
    TEXT,
    TEXT_FAINT,
    TEXT_MUTED,
    TYPE_SCALE,
    VIOLET,
    WHITE,
    dpi_scale,
    scaled_spacing,
)

# The 12 named accent choices (§3.8): (name, accent, accent_2).
# Every entry carries its display name — the picker never shows a
# nameless swatch again. Order matches THEMES; "Cyan" is default.
ACCENT_CHOICES: tuple[tuple[str, str, str], ...] = tuple(
    (name, THEMES[name]["accent"], THEMES[name]["accent_2"])
    for name in (
        "Cyan", "Sunset", "Violet", "Graphite", "Aurora", "Ember",
        "Mono", "Rose", "Contrast", "Amber", "Crimson", "Light",
    )
    if name in THEMES
)

# Accent choices that are NOT usable as an orb-safe accent: a red
# orb reads as an error state (§7 A7). Crimson is kept as a UI
# accent choice; orb_triple() maps it to a safe triple.
ACCENT_NAMES = tuple(name for name, _a, _b in ACCENT_CHOICES)

THEME_MODES = ("Dark", "Light", "System")

# The house highlight (Cyan theme) — a token-derived value, not
# a literal, so the colour-literal guard needs no entry here.
_HOUSE_HIGHLIGHT = THEMES["Cyan"]["highlight"]

# Contrast floor (§3.1/§3.8, D4): every text-on-surface pair
# >= 4.5:1, or the accent falls back to cyan.
CONTRAST_FLOOR = 4.5


def contrast_ratio(hex_a: str, hex_b: str) -> float:
    """WCAG contrast ratio between two #RRGGBB colours."""
    la, lb = _luminance(hex_a), _luminance(hex_b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def detect_system_mode() -> str:
    """'Dark' or 'Light' from the OS, best effort (System mode).

    Qt 6.5+ styleHints().colorScheme() first; Windows registry
    fallback (AppsUseLightTheme); anything unavailable returns
    'Dark' (the house default) rather than raising.
    """
    try:
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtCore import Qt

        app = QGuiApplication.instance()
        if app is not None:
            scheme = app.styleHints().colorScheme()
            if scheme == Qt.ColorScheme.Dark:
                return "Dark"
            if scheme == Qt.ColorScheme.Light:
                return "Light"
    except Exception:  # noqa: BLE001 — no Qt / no hints, fall through
        pass
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return "Light" if int(value) == 1 else "Dark"
    except Exception:  # noqa: BLE001 — non-Windows / no key
        return "Dark"


@dataclass(frozen=True)
class Theme:
    """A fully resolved theme — every token, no regex, no lookup.

    ``surface_l0/l1/l2`` are the monotonic Obsidian levels (§3.1);
    ``surface_1/2`` are the legacy spellings kept for the QSS
    template until its surface migration (P9 follow-up) — they
    always equal the matching legacy values, never the L-values.
    ``type_sizes`` / ``spacing`` are already scaled by
    ``font_scale`` / ``density`` (token multipliers BEFORE
    substitution, §3.8). ``mode`` is Dark/Light/System; ``accent``
    is the chosen accent name inside the mode.
    """

    mode: str = "Dark"
    accent: str = "Cyan"
    bg: str = BG
    surface_l0: str = SURFACE_L0
    surface_l1: str = SURFACE_L1
    surface_l2: str = SURFACE_L2
    surface_1: str = SURFACE_1
    surface_2: str = SURFACE_2
    text: str = TEXT
    text_muted: str = TEXT_MUTED
    text_faint: str = TEXT_FAINT
    accent_hex: str = ACCENT
    accent_2: str = ACCENT_2
    highlight: str = _HOUSE_HIGHLIGHT
    line_subtle: str = LINE_SUBTLE
    line_strong: str = LINE_STRONG
    violet: str = VIOLET
    amber: str = AMBER
    ok: str = OK
    danger: str = DANGER
    focus_border: str = FOCUS_BORDER
    input_bg: str = INPUT_BG
    selection_bg: str = SELECTION_BG
    code_bg: str = CODE_BG
    status_strip_bg: str = STATUS_STRIP_BG
    font_scale: float = 1.0
    density: str = "comfortable"
    dpi: float = 1.0
    type_sizes: dict = field(default_factory=dict)
    spacing: dict = field(default_factory=dict)

    def is_light(self) -> bool:
        return _luminance(self.bg) > 0.5

    def type_size(self, name: str) -> float:
        return self.type_sizes.get(name, TYPE_SCALE[name])

    def spacing_px(self, name: str) -> int:
        return self.spacing.get(name, 0)

    def tokens(self) -> dict:
        """The full token dict for _QSS substitution (incl. legacy
        ${TOKEN} spellings, so unmigrated widgets keep working
        during the migration — §7 A5 shim, deleted at count zero).
        """
        out = {
            "BG": self.bg,
            "SURFACE_L0": self.surface_l0,
            "SURFACE_L1": self.surface_l1,
            "SURFACE_L2": self.surface_l2,
            "SURFACE_1": self.surface_1,
            "SURFACE_2": self.surface_2,
            "TEXT": self.text,
            "TEXT_MUTED": self.text_muted,
            "TEXT_FAINT": self.text_faint,
            "ACCENT": self.accent_hex,
            "ACCENT_2": self.accent_2,
            "HIGHLIGHT": self.highlight,
            "LINE_SUBTLE": self.line_subtle,
            "LINE_STRONG": self.line_strong,
            "BORDER": self.line_subtle,
            "BORDER_FAINT": self.line_subtle,
            "BORDER_STRONG": self.line_strong,
            "BORDER_TOP": self.line_strong,
            "CARD_TOP": self.line_strong,
            "VIOLET": self.violet,
            "AMBER": self.amber,
            "WARNING": self.amber,
            "OK": self.ok,
            "EMERALD": self.ok,
            "SUCCESS": self.ok,
            "DANGER": self.danger,
            "FOCUS_BORDER": self.focus_border,
            "INPUT_BG": self.input_bg,
            "SELECTION_BG": self.selection_bg,
            "CODE_BG": self.code_bg,
            "STATUS_STRIP_BG": self.status_strip_bg,
            "TYPE_DISPLAY": self.type_size("display"),
            "TYPE_TITLE": self.type_size("title"),
            "TYPE_SECTION": self.type_size("section"),
            "TYPE_CHAT_BODY": self.type_size("chat_body"),
            "TYPE_BODY": self.type_size("body"),
            "TYPE_CAPTION": self.type_size("caption"),
            "TYPE_MICRO": self.type_size("micro"),
            "SPACING_XS": self.spacing_px("xs"),
            "SPACING_SM": self.spacing_px("sm"),
            "SPACING_MD": self.spacing_px("md"),
            "SPACING_LG": self.spacing_px("lg"),
            "SPACING_XL": self.spacing_px("xl"),
            "SPACING_XXL": self.spacing_px("xxl"),
            "SPACING_HERO": self.spacing_px("hero"),
        }
        return out

    def contrast_report(self) -> dict[str, float]:
        """Text-on-surface contrast for every pair (floor 4.5)."""
        pairs = {
            "text/bg": (self.text, self.bg),
            "text/l1": (self.text, self.surface_l1),
            "text/l2": (self.text, self.surface_l2),
            "muted/bg": (self.text_muted, self.bg),
            "muted/l1": (self.text_muted, self.surface_l1),
            "faint/bg": (self.text_faint, self.bg),
        }
        return {k: contrast_ratio(a, b) for k, (a, b) in pairs.items()}

    def passes_contrast_floor(self) -> bool:
        return all(v >= CONTRAST_FLOOR
                   for v in self.contrast_report().values())


def resolve_theme(
    theme=None,
    mode: str = "Dark",
    font_scale: float = 1.0,
    density: str = "comfortable",
    dpi_source=None,
) -> Theme:
    """Resolve a theme name / dict / Theme into a full Theme.

    ``theme``: None (house Cyan), a THEMES name, a theme dict
    (derive_theme() output), or an existing Theme (re-resolved
    with the new scale/density). ``mode``: Dark/Light/System —
    Light overrides the chrome to the Light values; System
    resolves via detect_system_mode() at call time. Font scale
    multiplies type tokens (rounded to 0.5px); density scales the
    spacing grid (§3.4). Both happen BEFORE substitution — the
    sheet never sees a regex font/padding pass from this path.
    """
    if isinstance(theme, Theme):
        base_name, base_dict = theme.accent, None
    elif theme is None:
        base_name, base_dict = "Cyan", None
    elif isinstance(theme, str):
        if theme not in THEMES:
            raise ValueError(
                f"unknown theme {theme!r}; choose from {sorted(THEMES)}")
        base_name, base_dict = theme, THEMES[theme]
    elif isinstance(theme, dict):
        validate_theme_dict(theme)
        base_name, base_dict = theme.get("name", "Custom"), theme
    else:
        raise ValueError("theme must be None, a THEMES name, a dict, "
                         f"or a Theme, got {theme!r}")
    if mode not in THEME_MODES:
        raise ValueError(
            f"mode must be one of {THEME_MODES}, got {mode!r}")
    if density not in ("comfortable", "compact"):
        raise ValueError(f"density must be comfortable/compact, "
                         f"got {density!r}")
    scale = validate_font_scale(font_scale)

    effective_mode = mode
    if mode == "System":
        effective_mode = detect_system_mode()

    if base_dict is None:
        base_dict = THEMES[base_name]
    resolved = _resolve_theme(base_dict)

    def _readable(colour: str, background: str) -> str:
        if contrast_ratio(colour, background) >= CONTRAST_FLOOR:
            return colour
        target = BLACK if _luminance(background) > 0.5 else WHITE
        for step in range(1, 21):
            candidate = _mix(colour, target, step / 20)
            if contrast_ratio(candidate, background) >= CONTRAST_FLOOR:
                return candidate
        return target

    # Light chrome: the Light values relabelled onto the v2
    # levels (§3.1). The accent stays the chosen accent unless
    # the caller picked the Light theme itself (deepened blue).
    if effective_mode == "Light":
        bg = LIGHT_BG
        surface_l1, surface_l2 = LIGHT_SURFACE_L1, LIGHT_SURFACE_L2
        text, text_muted, text_faint = (
            LIGHT_TEXT, LIGHT_TEXT_MUTED, LIGHT_TEXT_FAINT)
        if base_name == "Light":
            accent_hex, accent_2 = LIGHT_ACCENT, LIGHT_ACCENT_2
        else:
            accent_hex, accent_2 = resolved["accent"], resolved["accent_2"]
        accent_hex = _readable(accent_hex, bg)
        accent_2 = _readable(accent_2, bg)
        highlight = _readable(_mix(accent_hex, BLACK, 0.10), bg)
        line_subtle = f"rgba({_triplet(text)}, 36)"
        line_strong = f"rgba({_triplet(text)}, 102)"
        input_bg = surface_l2
        selection_bg = accent_hex
        code_bg = CODE_BG
        status_strip_bg = STATUS_STRIP_BG
        surface_1 = WHITE
        surface_2 = LIGHT_SURFACE_L2
    else:
        bg = resolved["bg"]
        surface_l1 = resolved.get("surface_l1", SURFACE_L1)
        surface_l2 = resolved.get("surface_l2", SURFACE_L2)
        text, text_muted, text_faint = (
            resolved["text"], resolved["text_muted"],
            resolved["text_faint"])
        accent_hex = _readable(resolved["accent"], bg)
        accent_2 = _readable(resolved["accent_2"], bg)
        highlight = _readable(resolved["highlight"], bg)
        if _luminance(bg) > 0.5:
            line_subtle = f"rgba({_triplet(text)}, 36)"
            line_strong = f"rgba({_triplet(text)}, 102)"
        else:
            line_subtle = LINE_SUBTLE
            line_strong = LINE_STRONG
        input_bg = resolved["input_bg"]
        selection_bg = (
            accent_hex if _luminance(bg) > 0.5
            else resolved["selection_bg"])
        code_bg = CODE_BG
        status_strip_bg = STATUS_STRIP_BG
        surface_1 = resolved.get("surface_1", SURFACE_1)
        surface_2 = resolved.get("surface_2", SURFACE_2)

    focus_border = resolved.get("focus_border")
    if effective_mode == "Light" or not focus_border:
        focus_border = f"1px solid {accent_hex}"

    def _round_half(value: float) -> float:
        return round(value * 2) / 2

    type_sizes = {
        name: _round_half(size * scale)
        for name, size in TYPE_SCALE.items()
    }
    spacing = {
        name: scaled_spacing(value, density)
        for name, value in (
            ("xs", 4), ("sm", 8), ("md", 12), ("lg", 16),
            ("xl", 24), ("xxl", 32), ("hero", 48),
        )
    }
    return Theme(
        mode=effective_mode,
        accent=base_name,
        bg=bg,
        surface_l0=bg if effective_mode == "Dark" else bg,
        surface_l1=surface_l1,
        surface_l2=surface_l2,
        surface_1=surface_1,
        surface_2=surface_2,
        text=text,
        text_muted=text_muted,
        text_faint=text_faint,
        accent_hex=accent_hex,
        accent_2=accent_2,
        highlight=highlight,
        line_subtle=line_subtle,
        line_strong=line_strong,
        input_bg=input_bg,
        selection_bg=selection_bg,
        code_bg=code_bg,
        status_strip_bg=status_strip_bg,
        focus_border=focus_border,
        font_scale=scale,
        density=density,
        dpi=dpi_scale(dpi_source),
        type_sizes=type_sizes,
        spacing=spacing,
    )
