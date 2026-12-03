#!/usr/bin/env python3
"""Build-time check for the bundled Lite pack (commercial Phase 2).

The 6.3.0 installer bundles the Lite brain pack ONLY — GitHub
Releases caps a single asset at 2 GiB, so the full Balanced /
Quality packs cannot ride in the installer. The freeze step
(installer/vyuk.spec) bundles whatever sits under assets/, so
the Lite files must be STAGED there before freezing: copy the
Lite GGUF, Kokoro voice, Piper voice, Vosk wake model and
Whisper snapshot into assets/ (see
installer/WINDOWS_BUILD_CHECKLIST.md, Phase 2 addendum), then
run this script:

    python installer/check_lite_pack.py --require

Exit 0: every Lite file is present over its readiness floor and
the staged total fits the asset cap. Exit 1 (with --require):
a file is missing / short, or the staged total alone already
breaks the 2 GiB cap — the release build must NOT proceed, or
it ships an installer whose "bundled brain" is a hole the
first run then has to download whole. Without --require it
only prints the status and exits 0 (so a dev box without the
pack staged is a note, not a failure).

--verify-sha additionally checks the Lite GGUF against the
SHA-256 pinned in core/model_tiers.py, and the Whisper small
model.bin against the pin in core/voice/local_assets_whisper.py
WHISPER_MODEL_SHA256["small"] (streaming; the two hashed files
are ~1.1 GB and ~484 MB, so this takes a few seconds - the
release step runs it, a quick dev check need not).

--without-whisper skips the Whisper snapshot row entirely:
the release build leaves Whisper out of the installer to stay
under the 2 GiB asset cap, and faster-whisper fetches it on
first run instead (see installer/WINDOWS_BUILD_CHECKLIST.md).
The staged total then counts only the bundled files.

Stdlib only, plus core/install_polish.py for the pack table.
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

_TREE_ROOT = Path(__file__).resolve().parent.parent
if str(_TREE_ROOT) not in sys.path:
    sys.path.insert(0, str(_TREE_ROOT))

from core.install_polish import (  # noqa: E402
    LITE_PACK_FILES, LITE_PACK_WARN_BYTES, MAX_INSTALLER_ASSET_BYTES,
    format_bytes,
)
from core.model_tiers import MODEL_TIERS  # noqa: E402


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
            if path.is_file():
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


def check_lite_pack(assets_dir: str | Path,
                    *, verify_sha: bool = False,
                    without_whisper: bool = False):
    """(ok, lines, total_bytes) for the staged Lite pack under
    `assets_dir`. ok is False when any file is missing/short, a
    whisper snapshot has no usable model.bin, or the staged total
    alone breaks the GitHub asset cap. Lines are plain status,
    one per file plus a total — no file content is ever read
    except for the optional GGUF hash. With without_whisper the
    Whisper snapshot row is skipped whole (not staged, not
    counted): the release leaves Whisper to first-run download
    so the installer fits the cap."""
    root = Path(assets_dir)
    lines: list[str] = []
    total = 0
    ok = True
    if not root.is_dir():
        return (False,
                [f"MISSING: assets dir not found: {root} — stage the "
                 "Lite pack into assets/ before freezing (see "
                 "installer/WINDOWS_BUILD_CHECKLIST.md)."],
                0)
    for rel, floor, kind in LITE_PACK_FILES:
        if without_whisper and kind == "whisper":
            lines.append(f"SKIPPED: {rel} — left to first-run download "
                         "(--without-whisper)")
            continue
        path = root / rel
        if kind == "file":
            try:
                size = path.stat().st_size if path.is_file() else 0
            except OSError:
                size = 0
            total += size
            if size <= floor:
                ok = False
                have = (f"{format_bytes(size)}" if size else "missing")
                lines.append(f"MISSING/SHORT: {rel} — {have}, needs "
                             f"over {format_bytes(floor)}")
                continue
            lines.append(f"OK: {rel} — {format_bytes(size)}")
            if rel.endswith(".gguf") and verify_sha:
                expected = MODEL_TIERS["lite"]["sha256"]
                actual = _sha256_of(path)
                if actual != expected:
                    ok = False
                    lines.append("FAIL: Lite GGUF SHA-256 mismatch — "
                                 "the staged file is not the pinned "
                                 "Qwen3-1.7B release; re-stage it.")
                else:
                    lines.append("OK: Lite GGUF SHA-256 matches the "
                                 "pinned release.")
        elif kind == "tree":
            size = _tree_bytes(path)
            total += size
            acoustic = path / "am" / "final.mdl"
            try:
                acoustic_size = acoustic.stat().st_size \
                    if acoustic.is_file() else 0
            except OSError:
                acoustic_size = 0
            if size <= floor or acoustic_size <= 1_000_000:
                ok = False
                lines.append(f"MISSING/SHORT: {rel} — extracted tree "
                             f"{format_bytes(size)} (acoustic model "
                             f"{format_bytes(acoustic_size)}), needs "
                             f"over {format_bytes(floor)} total with a "
                             "real acoustic model; re-stage it.")
            else:
                lines.append(f"OK: {rel} — {format_bytes(size)}")
        elif kind == "whisper":
            model_bin = path / "model.bin"
            try:
                size = model_bin.stat().st_size \
                    if model_bin.is_file() else 0
            except OSError:
                size = 0
            total += _tree_bytes(path)
            if size <= floor:
                ok = False
                lines.append(f"MISSING/SHORT: {rel}/model.bin — "
                             f"{format_bytes(size) if size else 'missing'}, "
                             f"needs over {format_bytes(floor)}")
            else:
                lines.append(f"OK: {rel}/model.bin — {format_bytes(size)}")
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
                                         "SHA-256 mismatch - the staged "
                                         "snapshot is not the pinned "
                                         "Systran/faster-whisper-small "
                                         "release; re-stage it.")
                        else:
                            lines.append("OK: Whisper small model.bin "
                                         "SHA-256 matches the pinned "
                                         "release.")
        else:  # pragma: no cover — table kinds are fixed above
            raise ValueError(f"unknown Lite pack kind: {kind!r}")
    lines.append(f"Total staged Lite pack: {format_bytes(total)}")
    if total >= MAX_INSTALLER_ASSET_BYTES:
        ok = False
        lines.append("FAIL: staged Lite pack alone is at/over the "
                     "GitHub Releases 2 GiB per-asset cap — the "
                     "installer .exe cannot fit. Slim the staged "
                     "pack before freezing.")
    elif total > LITE_PACK_WARN_BYTES:
        lines.append("WARNING: staged Lite pack is over "
                     f"{format_bytes(LITE_PACK_WARN_BYTES)} — the "
                     "installer .exe must stay under 2 GiB whole, "
                     "and the frozen app takes room too. Check the "
                     "built installer size before releasing.")
    return (ok, lines, total)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    require = "--require" in args
    verify_sha = "--verify-sha" in args
    without_whisper = "--without-whisper" in args
    assets_dir: str = str(_TREE_ROOT / "assets")
    if "--assets-dir" in args:
        idx = args.index("--assets-dir")
        if idx + 1 < len(args):
            assets_dir = args[idx + 1]
    ok, lines, _total = check_lite_pack(assets_dir, verify_sha=verify_sha,
                                        without_whisper=without_whisper)
    for line in lines:
        print(line)
    if require and not ok:
        print("FAIL: refusing a release freeze with an incomplete "
              "Lite pack — stage it into assets/ first (see "
              "installer/WINDOWS_BUILD_CHECKLIST.md).")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
