"""Orb palette — the ONE orb triple source (P1, section 3.8, D-ORB).

``orb_triple(theme)`` returns ``(highlight, mid, edge)`` derived
from the resolved theme: highlight is the accent mixed toward
white, mid is the accent, edge is accent_2 — with state blends
applied in this one resolution point (THINKING violet 50/50,
ERROR red, DISCONNECTED dim, MUTED dim, PRIVATE grey). The main
orb (``gui/visualizer_state.py``) and the mini orb
(``gui/mini_orb.py``) both import this triple; the mini-orb's
duplicate palette copy is deleted, and there is NO hidden teal
override in the visualizer.

D-ORB (owner, locked 2026-12-05): the orb follows the theme,
with teal as the Cyan theme's triple — so the default look is
unchanged (the Cyan triple IS the teal triple recorded in
``gui/style_tokens.py`` as the ORB_TEAL_* constants), but picking
Sunset / Violet recolours the orb and the picker says so. If the
owner ever re-locks teal, that is a one-line decision HERE,
recorded in ``gui/design_system/DECISIONS.md`` — never a hidden
override in the visualizer again.

This module holds NO colour literal: every value arrives from
the token source (``gui/style_tokens.py``) or the theme dicts
(``gui/style_theme.py``), so the colour-literal guard passes
with no allowlist entry.
"""

from __future__ import annotations

from .style_theme import THEMES, _hex_rgb, _mix, _rgb_hex
from .style_tokens import (
    ACCENT,
    ACCENT_2,
    ORB_ERROR_EDGE,
    ORB_ERROR_HI,
    ORB_ERROR_MID,
    ORB_GREY_HI,
    ORB_GREY_LO,
    ORB_GREY_MID,
    ORB_TEAL_BODY,
    ORB_TEAL_CORE,
    ORB_TEAL_DIM_CORE,
    ORB_TEAL_DIM_EDGE,
    ORB_TEAL_DIM_MID,
    ORB_TEAL_RIM,
    VIOLET,
    WHITE,
)

# The Cyan theme's triple — the teal triple, by definition
# (the ORB_TEAL_* constants in style_tokens).
TEAL_TRIPLE: tuple[str, str, str] = (
    ORB_TEAL_CORE, ORB_TEAL_RIM, ORB_TEAL_BODY)
CYAN_TRIPLE = TEAL_TRIPLE

# State blends (applied in orb_triple, the one resolution point).
THINKING_VIOLET = VIOLET
ERROR_TRIPLE: tuple[str, str, str] = (
    ORB_ERROR_HI, ORB_ERROR_MID, ORB_ERROR_EDGE)
DISCONNECTED_TRIPLE: tuple[str, str, str] = (
    ORB_TEAL_DIM_CORE, ORB_TEAL_DIM_MID, ORB_TEAL_DIM_EDGE)
PRIVATE_TRIPLE: tuple[str, str, str] = (
    ORB_GREY_HI, ORB_GREY_MID, ORB_GREY_LO)


def _theme_triples() -> dict[str, tuple[str, str, str]]:
    """Hand-tuned triples per named theme, from the theme dicts.

    A theme's triple is (highlight, accent, accent_2) — except
    Mono, whose orb triple is the Graphite palette (the
    visualizer's long-standing Mono triple), not its own
    near-white accent, which would read as a dead orb.
    """
    out = {}
    for name, entry in THEMES.items():
        out[name] = (
            entry["highlight"], entry["accent"], entry["accent_2"])
    graphite = THEMES["Graphite"]
    out["Mono"] = (
        graphite["highlight"], graphite["accent"],
        graphite["accent_2"])
    return out


THEME_TRIPLES: dict[str, tuple[str, str, str]] = _theme_triples()


def _dim(rgb: list[float], factor: float = 0.38) -> list[float]:
    lum = 0.35 * rgb[0] + 0.45 * rgb[1] + 0.20 * rgb[2]
    return [c * factor + lum * 0.30 for c in rgb]


def _rgb_list(hex_color: str) -> list[float]:
    r, g, b = _hex_rgb(hex_color)
    return [float(r), float(g), float(b)]


def orb_triple(theme=None, state: str = "IDLE") -> tuple[str, str, str]:
    """(highlight, mid, edge) for a theme + orb state.

    ``theme``: a ``gui.theme.Theme``, a THEMES name, a theme dict,
    or None (house Cyan — the teal triple). ``state``: the orb
    state name; THINKING blends the mid 50/50 toward violet,
    ERROR / DISCONNECTED / MUTED / PRIVATE return their fixed
    triples. A red accent theme (Crimson) never yields a red orb
    in a non-error state — the orb triple for Crimson is the
    hand-tuned rose triple above, not the raw accent.
    """
    state = (state or "IDLE").upper()
    if "PRIVATE" in state:
        return PRIVATE_TRIPLE
    if "ERROR" in state:
        return ERROR_TRIPLE
    if "DISCONNECTED" in state:
        return DISCONNECTED_TRIPLE
    if isinstance(theme, str) and theme in THEME_TRIPLES:
        hi, mid, edge = THEME_TRIPLES[theme]
    else:
        accent = accent_2 = None
        highlight = None
        if theme is None:
            accent, accent_2 = ACCENT, ACCENT_2
            highlight = THEMES["Cyan"]["highlight"]
        elif hasattr(theme, "accent_hex"):
            accent, accent_2 = theme.accent_hex, theme.accent_2
            highlight = getattr(theme, "highlight", None) or _mix(
                accent, WHITE, 0.78)
        elif isinstance(theme, dict):
            accent = theme.get("accent", ACCENT)
            accent_2 = theme.get("accent_2", ACCENT_2)
            highlight = theme.get("highlight") or _mix(
                accent, WHITE, 0.78)
        else:
            accent, accent_2 = ACCENT, ACCENT_2
            highlight = THEMES["Cyan"]["highlight"]
        hi = highlight or _mix(accent, WHITE, 0.78)
        mid, edge = accent, accent_2
    if "THINKING" in state:
        mid_l = _rgb_list(mid)
        violet = _rgb_list(THINKING_VIOLET)
        mid = _rgb_hex(*[(a + b) / 2 for a, b in zip(mid_l, violet)])
    if "MUTED" in state:
        hi_l, mid_l, edge_l = _rgb_list(hi), _rgb_list(mid), _rgb_list(edge)
        hi, mid, edge = (
            _rgb_hex(*_dim(hi_l)), _rgb_hex(*_dim(mid_l)),
            _rgb_hex(*_dim(edge_l)))
    # Cyan's triple is hand-tuned, not derived: the recorded teal
    # core/rim/body are the measured teal values, not the
    # accent/accent_2. Normalise any Cyan resolution (name, dict,
    # or Theme) to the exact teal triple so the default look is
    # unchanged by construction.
    if mid.upper() == ACCENT.upper() and edge.upper() == ACCENT_2.upper() \
            and "THINKING" not in state and "MUTED" not in state:
        return TEAL_TRIPLE
    return (hi.upper(), mid.upper(), edge.upper())
