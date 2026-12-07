#!/usr/bin/env python3
"""Build-time gate for the staged Mac slim pack (Mac Phase 7, Group A).

The Mac .dmg is a SLIM installer (Mac plan §7e + installer plan
§1): Whisper small is bundled, everything else streams in. The
freeze step (installer/vyuk-mac.spec) bundles whatever sits
under assets/, so the pack must be STAGED there before freezing:
stage the faster-whisper small snapshot + the Tesseract binary
into assets/ (see the staging contract below), then run:

    python installer/check_mac_pack.py --require

Exit 0: every staged row is present over its readiness floor,
nothing that must stream is staged, and the staged total fits
the asset cap. Exit 1 (with --require): a row is missing/short,
a stream-only model is staged, or the staged total alone
breaks the 2 GiB GitHub Releases per-asset cap. Without
--require it only prints the status and exits 0 (so a dev box
without the pack staged is a note, not a failure).

--verify-sha additionally checks the Whisper small model.bin
against the pin in core/voice/local_assets_whisper.py
WHISPER_MODEL_SHA256["small"] (streaming; the file is ~484 MB,
so this takes a few seconds — the release step runs it, a
quick dev check need not).

STAGING CONTRACT (what the runner stages, and where it comes
from — the .dmg workflow owns the steps, this script gates
their result):

* Whisper small snapshot -> assets/whisper/ (plain folder:
  model.bin + config.json + the rest of the
  Systran/faster-whisper-small snapshot; layout per
  core/voice/local_assets.py — "the small snapshot stages at
  <assets>/whisper/"). Floor: model.bin over 10 MB.
* GGUF local brain -> NOT STAGED. Any *.gguf anywhere under
  assets/ fails the gate: the 1.1 GB brain downloads on demand
  (first quota exhaustion, or the user picking local-only).
  This is the DIVERGENCE from the current Windows workflow,
  which stages the GGUF and leaves Whisper to first-run
  download — the Mac slim plan is the reverse (installer plan
  §1: "Whisper is the one thing that cannot wait"), and the
  Mac plan governs the Mac build.
* Voices (Kokoro/Piper/Vosk) -> NOT STAGED. Any file under
  assets/voices/ fails the gate: voices stream on first run,
  in order, before the first reply is spoken (installer plan
  §1 + F2/F3); the Vosk wake model arrives second. Staging
  them would push the .dmg past its ~800 MB target for no
  first-wow gain.
* Tesseract binary -> assets/ocr/tesseract (D-MAC-8: bundle
  the binary). Source: the Homebrew tesseract 5.5.5 bottle
  for arm64_sequoia (min macOS 15, D-MAC-1):
      https://ghcr.io/v2/homebrew/core/tesseract/blobs/sha256:14d926e272b15e66c191a55f51a142b5bee5c4174dea1ad5f37bbd37468ee850
  sha256 14d926e272b15e66c191a55f51a142b5bee5c4174dea1ad5f37bbd37468ee850
  (verified 2026-12-04 from the Homebrew formula API,
  https://formulae.brew.sh/api/formula/tesseract.json; the
  workflow re-reads that API and fails if the pinned hash
  moved). There is NO x86_64 macOS bottle for 5.5.5 (same
  API response — arm64 only), so the Intel slice comes from
  conda-forge (tesseract 5.5.5 osx-64, fetched with
  micromamba --platform=osx-64 on the arm64 runner) and the
  two slices are lipo'd into one universal2 binary, same for
  the dylibs.
  The bottle's binary links Homebrew dylibs by absolute
  path, so staging ALSO copies lib/*.dylib to
  assets/ocr/lib/ and rewrites the load commands with
  install_name_tool (... -> @loader_path/lib/...) — a
  staged binary still pointing at /opt/homebrew would fail
  on a stranger's Mac with no Homebrew. Then chmod +x.
  Runner verification (not runnable on Linux): `lipo -info`
  shows both slices, `otool -L` shows no /opt/homebrew or
  /usr/local absolute path. This script gates what Linux
  can check: Mach-O magic (thin or fat), the exec bit, and
  tessdata beside it.
* tessdata -> assets/ocr/tessdata/ (eng.traineddata +
  hin.traineddata, already in-repo — NOT fetched). The
  frozen app resolves it via tesseract_path() /
  tessdata_dir() (core/voice/local_assets_tesseract.py);
  TESSDATA_PREFIX is published from the resolved dir, so
  the Homebrew binary's compiled-in tessdata path is never
  consulted.

SIZE TARGET: the .dmg target is ~800 MB compressed
(installer plan §0: frozen app ~0.5 GB uncompressed +
Whisper ~484 MB + launcher). The staged-assets total this
script prints is UNCOMPRESSED and covers only the staged
rows (Whisper + Tesseract + tessdata) — the frozen app
itself is not in it — so the target is a planning line, not
a precise gate: over-target warns, at/over the 2 GiB
per-asset cap fails. If the staged total alone is already
past ~800 MB, the .dmg cannot meet its target and the
staging is wrong (usually: a GGUF or a voice pack slipped
in — the gate fails on those first, so an over-target pass
means Whisper/Tesseract themselves grew).

Stdlib only, plus core/install_polish.py for the shared caps.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path

_TREE_ROOT = Path(__file__).resolve().parent.parent
if str(_TREE_ROOT) not in sys.path:
    sys.path.insert(0, str(_TREE_ROOT))

from core.install_polish import (  # noqa: E402
    MAX_INSTALLER_ASSET_BYTES,
    format_bytes,
)

# The .dmg target from installer plan §0 (compressed, whole
# installer). The staged-assets total is uncompressed and
# excludes the frozen app, so crossing this line warns rather
# than fails — see the module docstring.
MAC_SLIM_TARGET_BYTES = 800_000_000

# Whisper small snapshot floor: model.bin must clear it (same
# floor as the Lite pack's whisper row in check_lite_pack.py).
WHISPER_MODEL_BIN_FLOOR = 10_000_000

# Mach-O magic (big-endian): thin 32/64-bit, and the fat
# (universal2) magic a lipo'd binary carries.
_MACHO_MAGICS = (
    bytes.fromhex("FEEDFACE"),  # MH_MAGIC (32-bit)
    bytes.fromhex("FEEDFACF"),  # MH_MAGIC_64 (64-bit)
    bytes.fromhex("CEFAEDFE"),  # MH_CIGAM (32-bit, swapped)
    bytes.fromhex("CFFAEDFE"),  # MH_CIGAM_64 (swapped)
    bytes.fromhex("CAFEBABE"),  # FAT_MAGIC (universal)
    bytes.fromhex("CAFEBABF"),  # FAT_CIGAM (universal, swapped)
)

# Dylibs the staged Tesseract binary cannot run without (the
# bottle's load-bearing pair — the rest of the bottle's lib/
# is Homebrew support libraries the binary never loads).
_TESSERACT_REQUIRED_DYLIBS = ("libtesseract", "liblept")


def _whisper_small_sha256() -> str | None:
    """The pinned SHA-256 for the Whisper small model.bin, read
    out of core/voice/local_assets_whisper.py WITHOUT importing
    the voice stack (this checker is stdlib-only). None when the
    pin cannot be found - the caller fails closed, never skips."""
    try:
        text = (_TREE_ROOT / "core" / "voice"
                / "local_assets_whisper.py").read_text(encoding="utf-8")
    except OSError:
        return None
    block = re.search(
        r"WHISPER_MODEL_SHA256\s*=\s*\{([^}]*)\}", text, re.S)
    if not block:
        return None
    pin = re.search(
        r"WHISPER_SMALL_MODEL\s*:\s*\"([0-9a-f]{64})\"", block.group(1))
    return pin.group(1) if pin else None


def _tree_bytes(root: Path) -> int:
    total = 0
    if root.is_dir():
        for path in root.rglob("*"):
            if path.is_file() and not path.is_symlink():
                try:
                    total += path.stat().st_size
                except OSError:
                    pass
    return total


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _is_macho(path: Path) -> bool:
    """True when `path` starts with a Mach-O magic (thin or fat)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(4)
    except OSError:
        return False
    return head in _MACHO_MAGICS


def _lipo_archs(path: Path) -> list[str] | None:
    """``lipo -archs`` for `path` as a word list, or None when
    lipo is unavailable / the call fails. Wave 4d (W-63): the
    macOS-only slice check — the gate requires arm64 + x86_64,
    and only lipo can read slices (the magic only says fat).
    Never raises; an unreadable answer is None, never a pass."""
    import shutil
    import subprocess

    if shutil.which("lipo") is None:
        return None
    try:
        proc = subprocess.run(
            ["lipo", "-archs", str(path)],
            capture_output=True, text=True, timeout=30)
    except Exception:  # noqa: BLE001 — a failing lipo is unknown
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.split()


def check_mac_pack(assets_dir: str | Path,
                   *, verify_sha: bool = False):
    """(ok, lines, total_bytes) for the staged Mac slim pack under
    `assets_dir`. ok is False when Whisper is missing/short, the
    Tesseract binary is missing/not-a-Mach-O/not-executable, the
    bundled tessdata is missing, a GGUF or any voice file is
    staged (both stream instead), or the staged total alone
    breaks the GitHub asset cap. Lines are plain status, one per
    row plus a total — no file content is ever read except for
    the optional Whisper hash and the 4-byte Mach-O magic."""
    root = Path(assets_dir)
    lines: list[str] = []
    ok = True
    if not root.is_dir():
        return (False,
                [f"MISSING: assets dir not found: {root} — stage the "
                 "Mac slim pack into assets/ before freezing (see "
                 "installer/check_mac_pack.py)."],
                0)
    total = _tree_bytes(root)

    # 1. Whisper small snapshot — bundled, the one thing that
    #    cannot wait (installer plan F1).
    model_bin = root / "whisper" / "model.bin"
    try:
        size = model_bin.stat().st_size if model_bin.is_file() else 0
    except OSError:
        size = 0
    if size <= WHISPER_MODEL_BIN_FLOOR:
        ok = False
        have = (f"{format_bytes(size)}" if size else "missing")
        lines.append(f"MISSING/SHORT: whisper/model.bin — {have}, "
                     f"needs over {format_bytes(WHISPER_MODEL_BIN_FLOOR)} "
                     "(stage the Systran/faster-whisper-small "
                     "snapshot at assets/whisper/)")
    else:
        lines.append(f"OK: whisper/model.bin — {format_bytes(size)}")
        if verify_sha:
            expected = _whisper_small_sha256()
            if expected is None:
                ok = False
                lines.append("FAIL: could not read the pinned "
                             "Whisper small SHA-256 from "
                             "core/voice/local_assets_whisper.py "
                             "- refusing to declare the snapshot "
                             "verified; re-stage it.")
            else:
                actual = _sha256_of(model_bin)
                if actual != expected:
                    ok = False
                    lines.append("FAIL: Whisper small model.bin "
                                 "SHA-256 mismatch — the staged "
                                 "snapshot is not the pinned "
                                 "Systran/faster-whisper-small "
                                 "release; re-stage it.")
                else:
                    lines.append("OK: Whisper small model.bin "
                                 "SHA-256 matches the pinned "
                                 "release.")

    # 2. GGUF — NOT staged (on demand). Any *.gguf under assets/
    #    is a wrong-shape pack, however small.
    ggufs = sorted(p for p in root.rglob("*.gguf") if p.is_file())
    if ggufs:
        ok = False
        lines.append("FAIL: GGUF staged (must stream on demand, "
                     "never ride in the .dmg): "
                     + ", ".join(str(p.relative_to(root))
                                 for p in ggufs))

    # 3. Voices — NOT staged (stream on first run). Any file
    #    under assets/voices/ is a wrong-shape pack.
    voices_dir = root / "voices"
    voice_files = sorted(p for p in voices_dir.rglob("*")
                         if p.is_file()) if voices_dir.is_dir() else []
    if voice_files:
        ok = False
        lines.append("FAIL: voice files staged (Kokoro/Piper/Vosk "
                     "stream on first run, never ride in the .dmg): "
                     + ", ".join(str(p.relative_to(root))
                                 for p in voice_files[:5])
                     + (f" (+{len(voice_files) - 5} more)"
                        if len(voice_files) > 5 else ""))

    # 4. Tesseract binary — bundled (D-MAC-8).
    tess = root / "ocr" / "tesseract"
    if not tess.is_file():
        ok = False
        lines.append("MISSING: ocr/tesseract — stage the macOS "
                     "Tesseract binary at assets/ocr/tesseract "
                     "(Homebrew 5.5.5 bottle, lipo'd universal2 — "
                     "see installer/check_mac_pack.py).")
    elif not _is_macho(tess):
        ok = False
        lines.append("FAIL: ocr/tesseract is not a Mach-O binary "
                     "(wrong file staged — the runner stages the "
                     "Homebrew bottle's bin/tesseract, lipo'd "
                     "universal2).")
    else:
        with open(tess, "rb") as fh:
            magic = fh.read(4)
        lines.append(f"OK: ocr/tesseract — "
                     f"{format_bytes(tess.stat().st_size)}"
                     f"{' (fat/universal)' if magic in (bytes.fromhex('CAFEBABE'), bytes.fromhex('CAFEBABF')) else ''}")
        # Wave 4d (W-63): on macOS the gate requires BOTH slices
        # — the merge step lipo's the arm64 bottle with the Intel
        # slice from the conda-forge osx-64 package, and a thin
        # binary must fail here, never ship. Off macOS (Linux lab
        # runs of this script, and its tests) there is no lipo to
        # ask, so the magic check above is the whole gate — the
        # thin/fat distinction is enforced where it can be read.
        if sys.platform == "darwin":
            arches = _lipo_archs(tess)
            if arches is None:
                lines.append("NOTE: ocr/tesseract — lipo is not "
                             "available, so the slice check was "
                             "skipped (Mach-O magic already passed).")
            elif "arm64" not in arches or "x86_64" not in arches:
                ok = False
                lines.append("FAIL: ocr/tesseract is not universal2 "
                             f"(lipo -archs: {' '.join(arches) or 'none'}) "
                             "— the merge step must lipo the arm64 "
                             "bottle with the Intel slice (see "
                             ".github/workflows/build-mac-dmg.yml); "
                             "a thin binary ships dead OCR on the "
                             "other chip.")
            else:
                lines.append("OK: ocr/tesseract — universal2 "
                             "(arm64 + x86_64)")
        if not os.access(tess, os.X_OK):
            ok = False
            lines.append("FAIL: ocr/tesseract is not executable — "
                         "chmod +x it at staging time (a staged "
                         "binary that lost its exec bit is skipped "
                         "by tesseract_path(), and the Homebrew "
                         "binary would shadow nothing).")
        lib_dir = root / "ocr" / "lib"
        if lib_dir.is_dir():
            present = {p.name for p in lib_dir.glob("*.dylib")}
            missing = [name for name in _TESSERACT_REQUIRED_DYLIBS
                       if not any(n.startswith(name)
                                  for n in present)]
            if missing:
                ok = False
                lines.append("FAIL: ocr/lib/ staged but missing "
                             "required dylib(s): "
                             + ", ".join(missing) + " — the staged "
                             "binary links them; copy the bottle's "
                             "lib/*.dylib beside it.")
            else:
                lines.append(f"OK: ocr/lib/ — {len(present)} "
                             "dylib(s) staged")
        else:
            lines.append("NOTE: ocr/lib/ not staged — the binary "
                         "must be self-contained (statically "
                         "linked) or it will fail on a Mac without "
                         "Homebrew; the runner verifies with "
                         "`otool -L` (no /opt/homebrew paths).")

    # 5. tessdata — in-repo, must ride along.
    tessdata = root / "ocr" / "tessdata"
    eng = tessdata / "eng.traineddata"
    if not eng.is_file():
        ok = False
        lines.append("MISSING: ocr/tessdata/eng.traineddata — the "
                     "bundled language data is in-repo; the staged "
                     "assets/ is missing it.")
    else:
        langs = sorted(p.name[:-len(".traineddata")]
                       for p in tessdata.glob("*.traineddata"))
        lines.append("OK: ocr/tessdata/ — "
                     + ", ".join(langs))

    lines.append(f"Total staged Mac slim pack: {format_bytes(total)}")
    if total >= MAX_INSTALLER_ASSET_BYTES:
        ok = False
        lines.append("FAIL: staged Mac slim pack alone is at/over "
                     "the GitHub Releases 2 GiB per-asset cap — the "
                     ".dmg cannot fit. Slim the staged pack before "
                     "freezing.")
    elif total > MAC_SLIM_TARGET_BYTES:
        lines.append("WARNING: staged Mac slim pack is over "
                     f"{format_bytes(MAC_SLIM_TARGET_BYTES)} (the "
                     ".dmg target, installer plan §0) — the frozen "
                     "app itself still has to fit beside it. Check "
                     "the built .dmg size before releasing.")
    return (ok, lines, total)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    require = "--require" in args
    verify_sha = "--verify-sha" in args
    assets_dir: str = str(_TREE_ROOT / "assets")
    if "--assets-dir" in args:
        idx = args.index("--assets-dir")
        if idx + 1 < len(args):
            assets_dir = args[idx + 1]
    ok, lines, _total = check_mac_pack(assets_dir,
                                       verify_sha=verify_sha)
    for line in lines:
        print(line)
    if require and not ok:
        print("FAIL: refusing a release freeze with a wrong-shape "
              "Mac slim pack — stage it into assets/ first (see "
              "installer/check_mac_pack.py).")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
