#!/usr/bin/env python3
"""Render the macOS .icns icon from the MINI ORB (Mac Phase 7, Group A).

The Mac app icon is the mini orb — the same mark as the browser
extension icon (browser_extension/icons/icon128.png) — rendered at
1024 px by the app's OWN Aura painter (gui/mini_orb.py
_AuraMiniCanvas._paint_aura: deep glass sphere, internal currents,
living core, fresnel rim; Cyan theme, IDLE state, voice energy
0.35, settled through 40 animation ticks so the glass contour and
particle sphere are in their resting pose). NOT
gui/assets/vyuk_icon.png: that is the diamond app icon, a
different mark (the 2026-12-04 icon mix-up — mini orb vs diamond
— is exactly what this script exists to prevent).

Run:
    python installer/make_mac_icon.py [--out installer/vyuk-mac.icns]

    --png-out <path>  also write the 1024 px render as PNG
                      (inspection; the .icns embeds the same image)

The render is headless: QT_QPA_PLATFORM=offscreen, no window is
ever shown. It needs PySide6 (the app's own Qt) and Pillow (PNG
encoding + .icns verification). The .icns is written by the small
writer below, not Pillow's own IcnsImagePlugin._save — Pillow
10.x writes 32–1024 px but drops the 16 px slot, and this icon
must carry all seven sizes (16/32/64/128/256/512/1024). The
container format is the documented one (magic 'icns', big-endian
lengths, one element per size): PNG elements for 32–1024 px
(ic11/icp5/icp6/ic07/ic13/ic08/ic14/ic09/ic10 — the set
iconutil generates, minus the JPEG2000 variants) and the classic
uncompressed is32 (raw interleaved RGB) + s8mk (raw alpha) pair
for 16 px. The file is verified after writing by parsing it back
with Pillow (all sizes present) and by checking the 1024 px
corners are transparent.

Fallback (only when the Qt painter cannot run at all — no
PySide6 on the build box, or the painter raises): the icon is
upscaled from browser_extension/icons/icon128.png (the shipped
128 px mini-orb render) with a loud WARNING on stdout/stderr.
An upscaled icon is visibly softer than a native 1024 px
render, so the fallback is a degraded icon, never a silent
one — and the warning names it. The fallback still writes a
valid .icns with all seven sizes.
"""

from __future__ import annotations

import io
import os
import struct
import sys
import types
from pathlib import Path

TREE_DIR = Path(__file__).resolve().parent.parent
SPEC_DIR = Path(__file__).resolve().parent

ORB_SIZE = 1024
ORB_ENERGY = 0.35
ORB_SETTLE_TICKS = 40
ICNS_SIZES = (16, 32, 64, 128, 256, 512, 1024)

# PNG element (OSType) per pixel size. Each size's PNG is stored
# under every OSType macOS reads for it: ic11 is the 32 px image
# as 16@2x, icp5 the same bytes as 32@1x, and so on — the set
# iconutil(1) writes for a full iconset.
_PNG_ELEMENTS = (
    (b"ic11", 32),   # 16x16 @2x
    (b"icp5", 32),   # 32x32 @1x
    (b"icp6", 64),   # 64x64 @1x (ic12 is the same bytes as 32@2x)
    (b"ic12", 64),
    (b"ic07", 128),  # 128x128 @1x
    (b"ic13", 256),  # 128x128 @2x
    (b"ic08", 256),  # 256x256 @1x
    (b"ic14", 512),  # 256x256 @2x
    (b"ic09", 512),  # 512x512 @1x
    (b"ic10", 1024),  # 512x512 @2x
)


def _register_voice_assistant_packages() -> None:
    """The gui modules import the frozen voice_assistant.* package
    names (gui/mini_orb.py does `from voice_assistant.core.
    gui_facade import ...`) — the alias is registered at runtime
    by doctor._register_package(), so this script registers it
    itself. Same shape as tests/test_jarvis_mark_i.py."""
    if str(TREE_DIR) not in sys.path:
        sys.path.insert(0, str(TREE_DIR))
    for key, path in (
        ("voice_assistant", str(TREE_DIR)),
        ("voice_assistant.core", str(TREE_DIR / "core")),
        ("voice_assistant.gui", str(TREE_DIR / "gui")),
    ):
        if key not in sys.modules:
            pkg = types.ModuleType(key)
            pkg.__path__ = [path]
            sys.modules[key] = pkg


def _render_orb_png() -> bytes:
    """The 1024 px orb render as PNG bytes, via the app's painter."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _register_voice_assistant_packages()
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QApplication

    from gui.mini_orb import _AuraMiniCanvas

    app = QApplication(sys.argv)
    canvas = _AuraMiniCanvas()
    canvas.set_state("IDLE")
    canvas.set_theme("Cyan")
    canvas.update_audio_data(ORB_ENERGY)
    # Settle the glass + sphere the same way the live 33 ms tick
    # would: the paint pass only reads the eased state, so an
    # unsettled first frame would freeze the contour mid-wobble.
    for _ in range(ORB_SETTLE_TICKS):
        canvas._tick()
    canvas.resize(ORB_SIZE, ORB_SIZE)

    image = QImage(ORB_SIZE, ORB_SIZE,
                   QImage.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    # paintEvent's own setup, minus the widget background: call
    # the app's Aura painter directly with the same arguments
    # paintEvent would pass, so no window background is ever
    # filled and the icon's corners stay transparent. (Rendering
    # the widget itself fills an opaque window background — the
    # live mini orb only looks transparent because its window
    # carries WA_TranslucentBackground.)
    highlight, mid, edge = canvas._palette()
    canvas._paint_aura(painter, ORB_SIZE / 2.0, ORB_SIZE / 2.0,
                       ORB_SIZE / 2.0, highlight, mid, edge,
                       canvas._energy, 1.0)
    painter.end()
    app.quit()

    # QImage -> PNG bytes without touching disk.
    from PySide6.QtCore import QBuffer, QIODevice
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise RuntimeError("Qt could not encode the orb render as PNG")
    return bytes(buffer.data())


def _fallback_orb_png() -> bytes:
    """The shipped 128 px mini-orb render, upscaled (degraded)."""
    from PIL import Image

    src = TREE_DIR / "browser_extension" / "icons" / "icon128.png"
    if not src.is_file():
        raise RuntimeError(
            "Qt painter unavailable AND fallback missing: "
            f"{src} not found — no mini-orb source to render from")
    print("WARNING: Qt orb painter unavailable — building the "
          ".icns by upscaling browser_extension/icons/icon128.png. "
          "The icon will be visibly softer than a native 1024 px "
          "render; install PySide6 and re-run to get the real one.",
          file=sys.stderr)
    print("WARNING: .icns built from upscaled icon128.png "
          "(degraded fallback — see above).")
    with Image.open(src) as im:
        im = im.convert("RGBA").resize(
            (ORB_SIZE, ORB_SIZE), Image.LANCZOS)
        out = io.BytesIO()
        im.save(out, "PNG")
        return out.getvalue()


def _png_bytes_for_sizes(master_png: bytes) -> dict[int, bytes]:
    """LANCZOS-downscaled PNG bytes per .icns size (16 included;
    the 16 px PNG is used only to derive the is32/s8mk pair —
    the .icns stores 16 px as raw RGB + alpha, not PNG)."""
    from PIL import Image

    with Image.open(io.BytesIO(master_png)) as master:
        master = master.convert("RGBA")
        if master.size != (ORB_SIZE, ORB_SIZE):
            raise RuntimeError(
                f"orb render is {master.size}, expected "
                f"{ORB_SIZE}x{ORB_SIZE}")
        out: dict[int, bytes] = {}
        for size in ICNS_SIZES:
            resized = master if size == ORB_SIZE else master.resize(
                (size, size), Image.LANCZOS)
            buf = io.BytesIO()
            resized.save(buf, "PNG")
            out[size] = buf.getvalue()
        return out


def _icns_bytes(png_by_size: dict[int, bytes]) -> bytes:
    """The .icns file bytes for the PNGs (plus the 16 px raw pair)."""
    from PIL import Image

    elements: list[tuple[bytes, bytes]] = []
    for ostype, size in _PNG_ELEMENTS:
        elements.append((ostype, png_by_size[size]))
    # 16 px: uncompressed is32 (raw interleaved RGB rows) +
    # s8mk (raw alpha rows) — the classic pair Pillow's reader
    # (read_32/read_mk) and macOS both understand.
    with Image.open(io.BytesIO(png_by_size[16])) as im16:
        rgba = im16.convert("RGBA")
        elements.append((b"is32", rgba.convert("RGB").tobytes()))
        elements.append((b"s8mk", rgba.split()[3].tobytes()))

    body = bytearray()
    for ostype, data in elements:
        body += ostype
        body += struct.pack(">I", 8 + len(data))
        body += data
    total = 8 + len(body)
    return b"icns" + struct.pack(">I", total) + bytes(body)


def _verify_icns(path: Path) -> list[str]:
    """Parse the written .icns back with Pillow; return problems."""
    from PIL import Image

    problems: list[str] = []
    try:
        with Image.open(path) as im:
            if im.format != "ICNS":
                problems.append(f"not an .icns file (format {im.format})")
                return problems
            sizes = im.info.get("sizes", [])
    except Exception as exc:  # noqa: BLE001 — verification must
        return [f"could not parse {path} as .icns: {exc}"]
    # (width, height, scale) triples Pillow reports; pixel sizes
    # covered = width * scale.
    covered = sorted({w * s for (w, _h, s) in sizes})
    for size in ICNS_SIZES:
        if size not in covered:
            problems.append(f"missing {size}px in {path} "
                            f"(covered: {covered})")
    if not problems:
        # The 1024 px image must keep transparent corners — an
        # opaque background fill would show as a square icon.
        # Read it directly from the file's ic10 element: parse
        # the raw element table.
        raw = path.read_bytes()
        if raw[:4] != b"icns":
            problems.append("bad .icns magic")
            return problems
        pos = 8
        png_1024 = None
        while pos + 8 <= len(raw):
            ostype = raw[pos:pos + 4]
            (length,) = struct.unpack(">I", raw[pos + 4:pos + 8])
            if length < 8 or pos + length > len(raw):
                problems.append(f"bad .icns element {ostype!r}")
                break
            if ostype == b"ic10":
                png_1024 = raw[pos + 8:pos + length]
            pos += length
        if png_1024 is None:
            problems.append("no ic10 (1024 px) element in .icns")
        else:
            with Image.open(io.BytesIO(png_1024)) as im:
                im = im.convert("RGBA")
                for x, y in ((0, 0), (1023, 0), (0, 1023),
                             (1023, 1023)):
                    if im.getpixel((x, y))[3] != 0:
                        problems.append(
                            "1024 px render is not transparent at "
                            f"corner {(x, y)} — the icon would show "
                            "as a square")
                        break
    return problems


def make_icon(out_path: Path, png_out: Path | None = None) -> Path:
    """Render + write the .icns; returns the written path."""
    try:
        master_png = _render_orb_png()
        source = "Qt orb painter (native 1024 px)"
    except Exception as exc:  # noqa: BLE001 — the fallback is
        # the defined behaviour when Qt cannot run here; only a
        # missing fallback source is fatal.
        print(f"NOTE: Qt orb render failed ({exc}); using the "
              "icon128.png upscale fallback.")
        master_png = _fallback_orb_png()
        source = "icon128.png upscale (DEGRADED fallback)"
    if png_out is not None:
        png_out.write_bytes(master_png)
    png_by_size = _png_bytes_for_sizes(master_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(_icns_bytes(png_by_size))
    problems = _verify_icns(out_path)
    if problems:
        raise RuntimeError("written .icns failed verification: "
                           + "; ".join(problems))
    print(f"Wrote {out_path} ({out_path.stat().st_size} bytes) "
          f"from {source}; sizes: "
          + ", ".join(str(s) for s in ICNS_SIZES) + " px.")
    return out_path


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    out = SPEC_DIR / "vyuk-mac.icns"
    png_out: Path | None = None
    if "--out" in args:
        out = Path(args[args.index("--out") + 1])
    if "--png-out" in args:
        png_out = Path(args[args.index("--png-out") + 1])
    try:
        make_icon(out, png_out)
    except Exception as exc:  # noqa: BLE001 — build script:
        print(f"ERROR: {exc}", file=sys.stderr)  # fail loudly
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
