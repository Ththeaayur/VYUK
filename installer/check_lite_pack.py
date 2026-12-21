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

--whisper-only (Wave 4c, W-73 — the SLIM installer gate):
check ONLY the Whisper snapshot row and nothing else. The
slim installer bundles Whisper and no other model, so the
Lite-pack rows (GGUF, Kokoro, Piper, Vosk) must NOT be
checked — a build machine that happens to hold them in
assets/ must not be asked about them, and their absence is
not a failure. The workflow's "Stage Whisper (slim installer)"
step runs this mode with --require --verify-sha before the
freeze. The size warning line is the slim target (~1.0 GB
whole-installer warning from the installer plan), not the
2 GiB asset cap: a staged snapshot past ~1.0 GB total leaves
no room for the frozen app + Whisper inside the slim target.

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
    if root.is_dir() and not root.is_symlink():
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


def check_lite_pack(assets_dir: str | Path,
                    *, verify_sha: bool = False,
                    without_whisper: bool = False,
                    whisper_only: bool = False,
                    kokoro_only: bool = False):
    """(ok, lines, total_bytes) for the staged Lite pack under
    `assets_dir`. ok is False when any file is missing/short, a
    whisper snapshot has no usable model.bin, or the staged total
    alone breaks the GitHub asset cap. Lines are plain status,
    one per file plus a total — no file content is ever read
    except for the optional GGUF hash. With without_whisper the
    Whisper snapshot row is skipped whole (not staged, not
    counted): the release leaves Whisper to first-run download
    so the installer fits the cap. With whisper_only (Wave 4c,
    W-73) ONLY the Whisper row is checked — the slim installer
    bundles Whisper and no other model, so the GGUF / voice /
    Vosk rows are neither required nor counted; the size line
    is judged against the slim target, not the 2 GiB cap.
    With kokoro_only (first-impression plan Phase 1, 2026-12-08)
    ONLY the two Kokoro voice rows are checked — the installer
    bundles the voice so she speaks on first launch, and the
    gate proves both files are present, over their floors, and
    (with --verify-sha) matching the SHA-256 pins in
    core/voice/local_assets_kokoro.py."""
    verify_sha = verify_sha is True
    without_whisper = without_whisper is True
    whisper_only = whisper_only is True
    kokoro_only = kokoro_only is True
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
    rows = LITE_PACK_FILES
    if whisper_only:
        rows = tuple(row for row in LITE_PACK_FILES
                     if row[2] == "whisper")
    if kokoro_only:
        rows = tuple(row for row in LITE_PACK_FILES
                     if row[0].startswith("voices/kokoro/"))
    for rel, floor, kind in rows:
        if without_whisper and kind == "whisper":
            lines.append(f"SKIPPED: {rel} — left to first-run download "
                         "(--without-whisper)")
            continue
        path = root / rel
        if kind == "file":
            try:
                size = path.stat().st_size if (
                    path.is_file() and not path.is_symlink()) else 0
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
            if rel.startswith("voices/kokoro/") and verify_sha:
                # First-impression plan Phase 1: the Kokoro voice
                # files are pinned in core/voice/local_assets_kokoro.py.
                from core.voice.local_assets_kokoro import (
                    KOKORO_MODEL_SHA256, KOKORO_VOICES_SHA256)
                expected = (KOKORO_MODEL_SHA256
                            if rel.endswith("kokoro-v1.0.onnx")
                            else KOKORO_VOICES_SHA256)
                actual = _sha256_of(path)
                if actual != expected:
                    ok = False
                    lines.append(f"FAIL: {rel} SHA-256 mismatch — the "
                                 "staged file is not the pinned "
                                 "kokoro-onnx model-files-v1.0 release; "
                                 "re-stage it.")
                else:
                    lines.append(f"OK: {rel} SHA-256 matches the pinned "
                                 "release.")
        elif kind == "tree":
            size = _tree_bytes(path)
            total += size
            acoustic = path / "am" / "final.mdl"
            try:
                acoustic_size = acoustic.stat().st_size \
                    if acoustic.is_file() \
                    and not acoustic.is_symlink() else 0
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
                    if model_bin.is_file() \
                    and not model_bin.is_symlink() else 0
            except OSError:
                size = 0
            total += _tree_bytes(path)
            companions = []
            for name in ("config.json", "tokenizer.json",
                         "vocabulary.txt"):
                mate = path / name
                try:
                    mate_size = mate.stat().st_size \
                        if mate.is_file() \
                        and not mate.is_symlink() else 0
                except OSError:
                    mate_size = 0
                if mate_size <= 0:
                    companions.append(name)
            if size <= floor:
                ok = False
                lines.append(f"MISSING/SHORT: {rel}/model.bin — "
                             f"{format_bytes(size) if size else 'missing'}, "
                             f"needs over {format_bytes(floor)}")
            elif companions:
                ok = False
                lines.append(
                    f"MISSING/SHORT: {rel} — model.bin is staged "
                    "but the snapshot cannot load without "
                    + ", ".join(companions)
                    + "; stage the whole faster-whisper-small "
                    "snapshot.")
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
    if any(row[0].startswith("voices/kokoro/") for row in rows):
        kokoro_dir = root / "voices" / "kokoro"
        counted = 0
        for rel, _floor, kind in rows:
            if kind == "file" and rel.startswith("voices/kokoro/"):
                staged = root / rel
                try:
                    counted += staged.stat().st_size \
                        if staged.is_file() \
                        and not staged.is_symlink() else 0
                except OSError:
                    pass
        extra = _tree_bytes(kokoro_dir) - counted
        if extra > 0:
            total += extra
            lines.append(
                "NOTE: voices/kokoro carries "
                f"{format_bytes(extra)} of extra staged files "
                "beyond the two voice files; the freeze bundles "
                "the whole folder, so they count in the total.")
    lines.append(f"Total staged Lite pack: {format_bytes(total)}")
    if whisper_only:
        # Wave 4c (W-73): the slim gate judges the staged
        # snapshot against the slim target, not the 2 GiB asset
        # cap — the whole installer (frozen app ~0.5 GB +
        # Whisper ~484 MB) must land near ~800 MB, so a staged
        # snapshot past ~1.0 GB is a failure, not a warning.
        if total >= 1_000_000_000:
            ok = False
            lines.append("FAIL: staged Whisper snapshot alone is over "
                         "~1.0 GB — the slim installer cannot fit its "
                         "~800 MB target with this snapshot. Re-stage "
                         "the pinned faster-whisper-small release.")
        return (ok, lines, total)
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
    known = {"--require", "--verify-sha", "--without-whisper",
             "--whisper-only", "--kokoro-only", "--assets-dir"}
    seen = set()
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg not in known or arg in seen:
            print(f"FAIL: unknown or repeated argument: {arg}")
            return 1
        seen.add(arg)
        if arg == "--assets-dir":
            if idx + 1 >= len(args) or args[idx + 1] in known:
                print("FAIL: --assets-dir needs a directory value.")
                return 1
            idx += 1
        idx += 1
    require = "--require" in args
    verify_sha = "--verify-sha" in args
    without_whisper = "--without-whisper" in args
    # Wave 4c (W-73): the slim gate — check ONLY the Whisper
    # snapshot row. Mutually exclusive with --without-whisper
    # (which skips the very row this mode exists to check).
    whisper_only = "--whisper-only" in args
    if whisper_only and without_whisper:
        print("FAIL: --whisper-only and --without-whisper contradict "
              "each other — one checks only Whisper, the other "
              "skips it.")
        return 1
    # First-impression plan Phase 1 (2026-12-08): the Kokoro gate —
    # check ONLY the two Kokoro voice rows. Mutually exclusive with
    # --whisper-only (which checks only Whisper).
    kokoro_only = "--kokoro-only" in args
    if kokoro_only and whisper_only:
        print("FAIL: --kokoro-only and --whisper-only contradict "
              "each other — one checks only Kokoro, the other "
              "only Whisper.")
        return 1
    if kokoro_only and without_whisper:
        print("FAIL: --kokoro-only and --without-whisper contradict "
              "each other — one checks only Kokoro, the other "
              "skips Whisper from the full pack.")
        return 1
    assets_dir: str = str(_TREE_ROOT / "assets")
    if "--assets-dir" in args:
        idx = args.index("--assets-dir")
        if idx + 1 < len(args):
            assets_dir = args[idx + 1]
    ok, lines, _total = check_lite_pack(assets_dir, verify_sha=verify_sha,
                                        without_whisper=without_whisper,
                                        whisper_only=whisper_only,
                                        kokoro_only=kokoro_only)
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
