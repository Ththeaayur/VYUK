"""
Phosphor Duotone icon family for VYUK (B-R1-6, 2026-11-09).

Replaces the single-stroke line-icon language (Phase 2 inline
templates + the Lucide bundle, 2026-11-02): every icon is now a
Phosphor Duotone icon — two tones, a primary fill at full
opacity and a secondary fill at 20% — bundled in
``gui/assets/icons/phosphor/`` and resolved through the
manifest (``gui/icon_manifest.py`` + ``core/w9_wiring.py``)
before the inline templates. The templates stay as the honest
fallback for names the bundle does not cover (``senses`` —
no Phosphor stem exists for the radar/sonar glyph).

Icons are rendered to QPixmap at the exact size + colour
needed, so every icon shares one visual language. The
duotone needs no loader change: the Phosphor SVGs carry
``fill="currentColor"`` with the secondary path at
``opacity="0.2"``, so the requested colour lands in both
tones automatically.
"""

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_TEMPLATES: dict[str, str] = {
    # P1 (§3.5): the 21 inline SVG templates are pruned to the
    # documented fallback only — names with NO Phosphor stem in
    # the bundled set (gui/assets/icons/phosphor/manifest.json,
    # 35 entries). Every other name resolves through the bundle;
    # a name in neither place is an error, not a silent glyph.
    # Fallback names: "senses" (radar/sonar — no Phosphor stem)
    # and "pencil" (Dictate — no Phosphor stem bundled).
    "senses": '<path d="M12 12h.01"/><path d="M15.5 8.5a5 5 0 1 0 0 7"/><path d="M18.4 5.6a9 9 0 1 0 0 12.8"/><path d="M12 12l6.5-6.5"/>',
    # pencil — Dictate (field-check fix #6, U3 #47): dictation
    # writes words down as a draft, so its button carries a
    # pencil, not a second mic — at the shipped 300 px panel
    # width the Dictate label collapses away and two mic glyphs
    # were all that was left to tell the controls apart.
    "pencil": '<path d="M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/><path d="M15 5l4 4"/>',
}

# One icon scale (§3.5): 16 inline/list, 20 buttons/nav/composer
# (default), 24 hero/empty-state/dialog severity. No other sizes.
ICON_SIZES = (16, 20, 24)

_cache: dict[tuple[str, str, int], QIcon] = {}


class UnknownIconError(KeyError):
    """make_icon() was asked for a name in neither the bundled
    manifest nor the template table (previously a bare KeyError
    with no context)."""


def _bundled_svg_path(name: str):
    """Resolve a bundled Phosphor SVG by reading the shipped
    manifest directly (no w9_wiring import).

    The bundle path in make_icon goes through w9_wiring, whose
    module import chain pulls in core.memory — and the test
    harness stubs that module, so the import fails and every
    bundled name falls through to the inline templates (which
    only carry the original few names). Reading the manifest
    JSON directly avoids the chain: the manifest is data, and
    its entries map name -> relative SVG path. Returns the
    absolute Path, or None when the name is not bundled."""
    try:
        from pathlib import Path as _Path
        import json as _json
        import sys as _sys
        _meipass = getattr(_sys, "_MEIPASS", None)
        if _meipass:
            manifest = (_Path(_meipass) / "gui" / "assets"
                        / "icons" / "phosphor" / "manifest.json")
        else:
            manifest = (_Path(__file__).resolve().parent / "assets"
                        / "icons" / "phosphor" / "manifest.json")
        if not manifest.is_file():
            return None
        data = _json.loads(manifest.read_text(encoding="utf-8"))
        entries = data.get("entries", [])
        wanted = name
        if "_" in wanted:
            wanted = wanted.replace("_", "-")
        for entry in entries:
            if entry.get("name") == wanted:
                rel = entry.get("path", "")
                if not rel:
                    return None
                return manifest.parent / rel
        return None
    except Exception:  # noqa: BLE001 — no bundle, templates below
        return None


def _render_bundled_svg(path, color: str, size: int) -> QIcon:
    """Render a bundled Phosphor duotone SVG to a QIcon."""
    from pathlib import Path as _Path
    from PySide6.QtCore import QByteArray as _BA
    from PySide6.QtGui import QPixmap as _PM
    from PySide6.QtSvg import QSvgRenderer as _SR
    from PySide6.QtGui import QPainter as _QP
    _svg = _Path(path).read_text(encoding="utf-8")
    _svg = _svg.replace("currentColor", color)
    _renderer = _SR(_BA(_svg.encode("utf-8")))
    # Look-fix 2026-11-24: the old `_pix.fill(0x00000000)` int
    # fill is read as a GlobalColor enum (color0 = opaque black),
    # so the pixmap never got an alpha channel and every bundled
    # icon rendered as a glyph on a solid black square tile
    # (sidebar, composer send/mic, window controls). Render
    # exactly like the template path below: transparent fill at
    # 2x with devicePixelRatio, so the glyph is transparent
    # outside its strokes.
    _pix = _PM(size * 2, size * 2)
    _pix.fill(Qt.GlobalColor.transparent)
    _painter = _QP(_pix)
    _renderer.render(_painter)
    _painter.end()
    _pix.setDevicePixelRatio(2)
    return QIcon(_pix)


def make_icon(name: str, color: str = None, size: int = 20) -> QIcon:
    """Render the named duotone icon in the given colour as a QIcon.

    Command Deck Phase E: the default icon colour is the muted
    text token; callers pass an explicit colour when they need one.
    ``size`` must be one of the §3.5 scale (16, 20, 24) — any
    other size raises ValueError, so no call site can invent a
    fifth icon size. Icons inherit TEXT_MUTED by default, accent
    only when active/selected, role colour only for status.
    """
    if size not in ICON_SIZES:
        raise ValueError(
            f"icon size must be one of {ICON_SIZES}, got {size!r}")
    if color is None:
        from .style import TEXT_MUTED as _DEFAULT_ICON_COLOR
        color = _DEFAULT_ICON_COLOR
    key = (name, color, size)
    if key in _cache:
        return _cache[key]
    # Conversion Wave 9: the v564 icon manifest is consulted first
    # (validated at load inside w9_wiring). With no bundling step
    # installed the manifest is empty and every name resolves to
    # missing, so loading falls through to the templates below —
    # the manifest FEEDS this loader, it never replaces it.
    try:
        from voice_assistant.core.gui_facade import w9_wiring as _w9
        _ref = _w9.resolve_icon(name)
        if _ref.available and _ref.path:
            icon = _render_bundled_svg(_ref.path, color, size)
            _cache[key] = icon
            return icon
    except Exception:  # noqa: BLE001 — direct manifest below
        pass
    # The w9_wiring import chain pulls in core.memory, which the
    # test harness stubs — so in the harness the bundle lookup
    # above always fails. Read the shipped manifest directly.
    try:
        _direct = _bundled_svg_path(name)
        if _direct is not None and _direct.is_file():
            icon = _render_bundled_svg(_direct, color, size)
            _cache[key] = icon
            return icon
    except Exception:  # noqa: BLE001 — templates are the fallback
        pass
    if name not in _TEMPLATES:
        raise UnknownIconError(
            f"unknown icon {name!r} (not in the bundled manifest "
            f"or the template table)")
    body = _TEMPLATES[name].replace("{color}", color)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'fill="none" stroke="{color}" stroke-width="1.8" '
        f'stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
    )
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    scale = 2  # render at 2x for crispness on high-DPI displays
    pix = QPixmap(size * scale, size * scale)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    renderer.render(painter)
    painter.end()
    pix.setDevicePixelRatio(scale)
    icon = QIcon(pix)
    _cache[key] = icon
    return icon


def make_icon_filled(name: str, color: str = None, size: int = 20) -> QIcon:
    """The Fill variant of a Phosphor stem, at the same size (§3.5).

    Active/selected state = the same stem in Fill, in accent, at
    the same size as the duotone idle. Honest limitation: no Fill
    SVG stems are bundled yet (the bundle is Duotone only, MIT),
    so today this renders the bundled Duotone stem with its
    primary path at full opacity — visually the same glyph at
    full strength, not a true Fill stem. Bundling the Fill stems
    (Phosphor, MIT, $0) is a named follow-up; the call sites and
    the size assert are already in place.
    """
    return make_icon(name, color=color, size=size)
