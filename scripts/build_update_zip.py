#!/usr/bin/env python3
"""Build the VYUK update zip (updates Phase 5, U-02 / U-15).

    python scripts/build_update_zip.py --tree PATH --out PATH.zip
        [--version 6.4.0] [--url https://.../vyuk-update-6.4.0.zip]
        [--verify]

What it does: zips the app-code tree at --tree (a source checkout
whose core/version.py IS the new version) into the update zip the
feed points at, and prints the manifest fields for that zip
(version, url, sha256) as JSON on stdout, plus the zip size and
file count.

Frozen Windows installs do not apply this zip: the frozen app
cannot load loose .py files, so the updater gates apply off there
and tells the user to download the new installer instead. This
builder serves source installs (and any future frozen updater
that replaces the whole install); a zip built from a frozen tree
is not a working Windows update.

ZIP SHAPE — bare tree, by design. The extractor
(core/health/updater_stage._extract_staged) accepts two shapes: a
bare tree (core/version.py at the zip root) or a tree wrapped in
one top folder named after the package root. The wrapped shape
keys on the RUNNING install's directory name, which the release
machine cannot know — a zip wrapped in the wrong name stages a
stray folder instead of a package tree. The bare tree has no such
dependency: the extractor handles it with no prefix. The
verifier (scripts/verify_update_zip.py)
checks both shapes with the extractor's own prefix rule, so a
wrapped zip still verifies — but the builder only ever emits the
bare shape.

U-15 (the version lie): the builder REFUSES (non-zero exit, clear
message) when the tree's core/version.py VERSION disagrees with
the requested --version. When --version is omitted, the tree's
own version is used — there is then nothing to disagree with.
A tree with no readable core/version.py is refused the same way.

Exclusions, by construction (the same protected set the updater
refuses — core/health/updater_protect._is_protected_rel, reused
here, not re-invented):
  * data/ — user data is never update payload (the extractor
    skips it; the builder never puts it in).
  * credential paths — .env, .env.* (except the shipped template
    .env.example), google_token.json, .vyuk_secret_key, at any
    depth.
  * .git/ and __pycache__/ — not payload (the version tree and
    the frozen tree carry neither as payload; __pycache__ is
    regenerable bytecode).
A symlink that points outside the tree is skipped; one that
points at a file inside the tree is stored as that file's
contents. The output zip itself is skipped when it sits inside
the tree.

Determinism: entries are stored in sorted path order with a
fixed timestamp (1980-01-01), so building the same tree twice
produces the same zip bytes and the same SHA-256.

--verify runs the pre-publish verifier (scripts/verify_update_zip.py)
against the built zip before any manifest field is printed: a
zip that fails verification emits NOTHING usable for the feed,
and the builder exits non-zero naming the failing rule. The
release runbook's sign step (packaging/sign_manifest.py) signs
only a manifest whose zip passed verification — see
docs/update-feed/README.md. The verifier includes the install-
manifest check: the tree must carry a SIGNED
install_manifest.json (+ .sig, same release key) covering its
*.py files, because apply_staged() refuses a staged tree whose
install manifest does not verify — a source tree needs one made
first (packaging/gen_install_manifest.py + sign_manifest.py). A
--public-key override exists for dev/test keys only; release
runs never pass it — the default is the pinned release key.

The zip is app code only: models, packs and user data are never
in it (Phase 0 measured ~24-28 MB for the 6.3.0 source tree).
No signing happens here — signing needs the offline release seed
and is a separate, deliberate step on the release machine.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.health.updater_paths import _read_version_file  # noqa: E402
from core.health.updater_paths import _sha256_of  # noqa: E402
from core.health.updater_protect import _is_protected_rel  # noqa: E402
from core.install_polish import GITHUB_RELEASES_URL  # noqa: E402

ZIP_FILENAME_TEMPLATE = "vyuk-update-{version}.zip"
_FIXED_DATE = (1980, 1, 1, 0, 0, 0)
_SKIP_DIRNAMES = {".git", "__pycache__"}


def _placeholder_url(version: str) -> str:
    """The Release-asset URL the feed will carry when the release
    is published under the usual asset name. A placeholder ONLY:
    pass --url with the real asset URL once the Release exists —
    the feed must never carry a URL nobody checked."""
    return (f"{GITHUB_RELEASES_URL}/download/v{version}/"
            f"{ZIP_FILENAME_TEMPLATE.format(version=version)}")


def collect_tree_files(tree: Path, out_path: Path | None = None
                       ) -> list[tuple[str, Path]]:
    """The (posix rel path, file path) pairs the zip will carry,
    sorted, after every exclusion in the module docstring. The
    output zip itself is excluded when it sits inside the tree.
    Symlinks to files inside the tree are stored as those files'
    contents; symlinks escaping the tree are skipped."""
    root = tree.resolve()
    entries: list[tuple[str, Path]] = []
    for path in sorted(root.rglob("*")):
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            continue
        if out_path is not None and path.resolve() == out_path:
            continue
        parts = rel.split("/")
        if parts[0] == "data":
            continue
        if any(part in _SKIP_DIRNAMES for part in parts):
            continue
        if _is_protected_rel(rel):
            continue
        if path.is_symlink():
            try:
                target = path.resolve()
            except OSError:
                continue
            if not target.is_file():
                continue
            try:
                target.relative_to(root)
            except ValueError:
                continue  # escapes the tree: never ship it
            entries.append((rel, target))
            continue
        if path.is_file():
            entries.append((rel, path))
    return entries


def build_update_zip(tree: Path, version: str, out: Path,
                     url: str | None = None) -> dict:
    """Builds the zip and returns the summary dict (version, zip,
    sha256, size_bytes, files, manifest fields). Raises
    ValueError with a plain-words refusal when the tree cannot be
    a release for `version` (U-15)."""
    tree = tree.resolve()
    if not tree.is_dir():
        raise ValueError(f"update tree is not a directory: {tree}")
    tree_version = _read_version_file(tree / "core" / "version.py")
    if tree_version is None:
        raise ValueError(
            f"tree {tree} has no readable core/version.py — "
            "refusing to build an update zip with no version proof")
    if tree_version != version:
        raise ValueError(
            f"tree version is {tree_version!r} but the requested "
            f"update version is {version!r} — refusing to build "
            "a zip that would claim a version its own tree does "
            "not carry (U-15). Build from the tree that IS the "
            "new version.")
    out = out.resolve() if out.is_absolute() else \
        (Path.cwd() / out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    entries = collect_tree_files(tree, out_path=out)
    if not entries:
        raise ValueError(
            f"tree {tree} has no shippable files — refusing to "
            "build an empty update zip")
    if "core/version.py" not in {rel for rel, _ in entries}:
        raise ValueError(
            "tree has no shippable core/version.py — refusing to "
            "build an update zip with no version proof")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED,
                         compresslevel=6) as archive:
        for rel, path in entries:
            info = zipfile.ZipInfo(rel, date_time=_FIXED_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            with open(path, "rb") as src:
                archive.writestr(info, src.read())
    sha256 = _sha256_of(out)
    size = out.stat().st_size
    return {
        "version": version,
        "zip": str(out),
        "sha256": sha256,
        "size_bytes": size,
        "files": len(entries),
        "manifest": {
            "version": version,
            "url": url if url is not None else _placeholder_url(
                version),
            "sha256": sha256,
        },
    }


def _run_verifier(zip_path: Path, version: str, tree: Path,
                  public_key_hex: str | None = None) -> int:
    """Runs scripts/verify_update_zip.py as a subprocess (the real
    CLI, not an in-process shortcut) and returns its exit code.
    The verifier's own stdout/stderr are forwarded to OUR stderr:
    this script's stdout is the JSON summary, and a VERIFIED line
    mixed into it would corrupt the manifest fields a caller
    parses out of it. `public_key_hex` is forwarded only for
    dev/test keys (see --public-key); release runs never pass
    it."""
    verifier = Path(__file__).resolve().parent / "verify_update_zip.py"
    cmd = [sys.executable, str(verifier), "--zip", str(zip_path),
           "--version", version, "--tree", str(tree)]
    if public_key_hex:
        cmd += ["--public-key", public_key_hex]
    result = subprocess.run(
        cmd, capture_output=True, text=True, check=False)
    for stream in (result.stdout, result.stderr):
        if stream:
            sys.stderr.write(stream)
            if not stream.endswith("\n"):
                sys.stderr.write("\n")
    return result.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the VYUK update zip for one version "
                    "(updates Phase 5, U-02/U-15).")
    parser.add_argument("--tree", required=True,
                        help="App-code tree to zip (source checkout "
                             "or frozen app tree — its "
                             "core/version.py IS the new version).")
    parser.add_argument("--version",
                        help="Update version to claim. Must match "
                             "the tree's core/version.py (U-15); "
                             "when omitted, the tree's version is "
                             "used.")
    parser.add_argument("--out", required=True,
                        help="Output zip path (a directory means "
                             "vyuk-update-<version>.zip inside it).")
    parser.add_argument("--url",
                        help="Release-asset URL the feed will "
                             "carry. When omitted, the manifest "
                             "field carries the usual Release-asset "
                             "URL as a placeholder — replace it "
                             "with the real asset URL once the "
                             "Release exists.")
    parser.add_argument("--verify", action="store_true",
                        help="Run the pre-publish verifier "
                             "(scripts/verify_update_zip.py) on the "
                             "built zip before printing manifest "
                             "fields; refuse to emit them when "
                             "verification fails.")
    parser.add_argument("--public-key",
                        help="64-hex-char Ed25519 public key the "
                             "verifier checks the tree's install "
                             "manifest against (dev/test only — "
                             "forwarded to --verify. Release runs "
                             "never pass this: the default is the "
                             "pinned release key).")
    args = parser.parse_args(argv)
    tree = Path(args.tree).expanduser()
    try:
        tree_version = _read_version_file(
            tree.resolve() / "core" / "version.py")
    except OSError:
        tree_version = None
    if args.version is not None:
        version = args.version
    elif tree_version is not None:
        version = tree_version
    else:
        print("FAIL: no --version given and the tree has no "
              "readable core/version.py — cannot tell what version "
              "this zip would claim.", file=sys.stderr)
        return 1
    out = Path(args.out).expanduser()
    if out.is_dir() or args.out.endswith(("/", "\\")):
        out = out / ZIP_FILENAME_TEMPLATE.format(version=version)
    try:
        summary = build_update_zip(tree, version, out, url=args.url)
    except ValueError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    if args.verify:
        code = _run_verifier(Path(summary["zip"]), version, tree,
                             public_key_hex=args.public_key)
        if code != 0:
            print("REFUSED: the built zip failed pre-publish "
                  "verification — no manifest fields emitted. "
                  "Fix the tree and rebuild.", file=sys.stderr)
            return 1
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
