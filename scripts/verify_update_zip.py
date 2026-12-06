#!/usr/bin/env python3
"""Pre-publish verifier for a VYUK update zip (updates Phase 5,
U-02 / U-15).

    python scripts/verify_update_zip.py --zip PATH.zip
        (--version 6.4.0 | --manifest PATH.json)
        [--tree PATH] [--record-out PATH]

Runs the extractor's rules against the zip BEFORE anything can
be signed: a zip that fails verification must never reach the
signing step (packaging/sign_manifest.py) or the feed.

Checks, in order — the first failure names its rule and the
verifier exits non-zero (every check still runs, so one run
names every broken rule, not just the first):
  zip_readable     the file is a readable zip at all.
  no_zip_slip      no entry escapes the staging directory
                   (../, absolute paths) — the extractor's
                   resolve check, run on the same effective
                   paths the extractor would stage.
  no_protected     no entry names a credential path
                   (core/health/updater_protect._is_protected_rel
                   — the same rule the extractor refuses whole).
  no_data_paths    no entry under data/ — user data is never
                   update payload; the builder excludes it by
                   construction, so a zip carrying it was not
                   built by the builder (the extractor would
                   silently drop it, and the staged inventory
                   would then not be the zip's contents).
  version_present  the zip carries core/version.py, readable.
  version_match    that version equals the expected version
                   (--version, or the "version" field of
                   --manifest; when both are given they must
                   agree). U-15, checked again before signing.
  manifest_signed  the zip carries a SIGNED install manifest
                   (install_manifest.json + .sig) that covers
                   every *.py file in the zip with matching
                   hashes, and whose signature verifies against
                   the pinned release public key (or --public-key
                   for a dev/test key). This is an APPLY-path
                   rule, not a shape nicety: apply_staged()
                   refuses a staged tree whose install manifest
                   does not verify, so a zip without a valid
                   signed manifest would pass every shape check
                   and then die at apply — the loopback end-to-
                   end proof (tests/test_updates_phase5_e2e.py)
                   caught exactly that. The verifier closes the
                   gap here, before signing.
  inventory        the per-file inventory the staging marker
                   would carry ({relpath: sha256}, computed from
                   the zip bytes exactly as _extract_staged
                   derives it) is non-empty.

ZIP SHAPES. The verifier mirrors the extractor's prefix rule
(core/health/updater_stage._extract_staged): when every file
entry sits under ONE top folder named after the package root,
that folder is stripped and the rest IS the package tree;
otherwise the zip is a bare tree. The package-root name comes
from --package-root-name, else the --tree directory's name,
else this repo's root name. A zip wrapped in a folder of any
other name is NOT unwrapped — it would stage a stray folder,
so its core/version.py is not found and version_present fails,
which is the honest report.

On success it writes a verification record (JSON) — by default
<zip>.verify.json next to the zip, or --record-out — carrying
the zip SHA-256, version, file count, the inventory SHA-256
(canonical JSON of the inventory, so the sign step can compare
it against the staged marker later), the checks that passed,
and a timestamp. The record is written on failure too, with
"ok": false and the failed checks named, so the runbook can
tell a zip that was never verified from one that failed. The
exit code is the verdict: 0 only when every check passed.

The verifier never extracts the zip to disk and never touches
the app: it hashes entry bytes in memory. It needs no seed —
the manifest check verifies a SIGNATURE against a PUBLIC key:
by default the release public key pinned in
core/health/updater_verify.py (read fresh at call time, so a
test can patch it), or --public-key <64 hex chars> for a dev /
test key. A --public-key run is a test run, never a release
verification: the release runbook's sign step trusts only the
pinned key.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.health import updater_verify as _updater_verify  # noqa: E402
from core.health.integrity import _manifest_excluded  # noqa: E402
from core.health.updater_paths import _read_version_file  # noqa: E402
from core.health.updater_protect import _is_protected_rel  # noqa: E402

_VERSION_REL = "core/version.py"
_MANIFEST_NAME = "install_manifest.json"
_MANIFEST_SIG_NAME = "install_manifest.json.sig"
_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _inventory_sha256(inventory: dict[str, str]) -> str:
    canonical = json.dumps(inventory, sort_keys=True,
                           separators=(",", ":"),
                           ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _effective_rels(names: list[str], root_name: str
                    ) -> tuple[dict[str, str], str]:
    """Maps each file entry name to the rel path the extractor
    would stage it at, mirroring _extract_staged's prefix rule
    exactly: one top folder named after the package root is
    stripped, otherwise names are used bare. Returns the
    {name: rel} map and the prefix that was stripped ("" when
    none). Directory entries (trailing "/") and empty names are
    dropped, as the extractor drops them."""
    files = [n for n in names if n and not n.endswith("/")]
    tops = {n.split("/")[0] for n in files}
    prefix = ""
    if len(tops) == 1 and tops.pop() == root_name:
        prefix = root_name + "/"
    return ({n: (n[len(prefix):] if prefix else n) for n in files},
            prefix)


def verify_update_zip(zip_path: Path, expected_version: str,
                      root_name: str,
                      public_key: bytes | None = None) -> dict:
    """Runs every check and returns the verification record
    ({"ok", "zip", "sha256", "version", "files",
    "inventory_sha256", "checks": [{"name", "ok", "detail"}],
    "verified_at"}). Never raises: an unreadable zip is a
    failed zip_readable check, not a crash. `public_key`
    overrides the pinned release key the install manifest is
    checked against — dev/test use only; the default is the
    pinned key, read fresh at call time so a suite can patch
    it (the integrity-module seam)."""
    record: dict = {
        "ok": False,
        "zip": zip_path.name,
        "sha256": None,
        "version": None,
        "files": 0,
        "inventory_sha256": None,
        "checks": [],
        "verified_at": _now_iso(),
    }

    def check(name: str, ok: bool, detail: str = "") -> bool:
        record["checks"].append({"name": name, "ok": ok,
                                 "detail": detail})
        return ok

    try:
        zip_bytes = zip_path.read_bytes()
    except OSError as exc:
        check("zip_readable", False, f"cannot read zip: {exc}")
        return record
    record["sha256"] = hashlib.sha256(zip_bytes).hexdigest()
    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        check("zip_readable", False, f"not a readable zip: {exc}")
        return record
    with archive:
        check("zip_readable", True, "readable zip")
        names = archive.namelist()
        rels, _prefix = _effective_rels(names, root_name)
        # -- zip-slip: the extractor's resolve check, on the
        # effective paths. A raw absolute name fails outright.
        staging_root = Path(tempfile.gettempdir()).resolve() \
            / "vyuk-verify-staging"
        slip: list[str] = []
        for name, rel in rels.items():
            if name.startswith("/") or _DRIVE_RE.match(name):
                slip.append(name)
                continue
            if not rel:
                continue
            target = (staging_root / rel).resolve()
            if target != staging_root and \
                    staging_root not in target.parents:
                slip.append(name)
        if not check("no_zip_slip", not slip,
                     "no entry escapes the staging directory"
                     if not slip else
                     "entries escaping the staging directory: "
                     + ", ".join(sorted(slip)[:5])):
            # A slipping zip is unsafe to read further as staged
            # paths — still run the remaining shape checks on the
            # raw rels, which cannot escape this process.
            pass
        # -- credential paths (the extractor refuses the whole
        # zip for any one of these).
        protected = sorted({rel for rel in rels.values()
                            if rel and _is_protected_rel(rel)})
        check("no_protected", not protected,
              "no credential paths" if not protected else
              "credential paths in zip: " + ", ".join(protected[:5]))
        # -- data/ payload (the builder excludes it; the
        # extractor would silently drop it).
        data_paths = sorted({rel for rel in rels.values()
                             if rel == "data"
                             or rel.startswith("data/")})
        check("no_data_paths", not data_paths,
              "no data/ entries" if not data_paths else
              "data/ entries in zip: " + ", ".join(data_paths[:5]))
        # -- inventory: what the staging marker would carry.
        inventory: dict[str, str] = {}
        unreadable: list[str] = []
        for name, rel in sorted(rels.items()):
            if not rel:
                continue
            try:
                digest = hashlib.sha256(
                    archive.read(name)).hexdigest()
            except Exception as exc:  # noqa: BLE001 — a bad entry
                unreadable.append(f"{name} ({exc})")
                continue
            inventory[Path(rel).as_posix()] = digest
        record["files"] = len(inventory)
        record["inventory_sha256"] = _inventory_sha256(inventory) \
            if inventory else None
        if unreadable:
            check("inventory", False,
                  "unreadable entries: " + "; ".join(unreadable[:5]))
        else:
            check("inventory", bool(inventory),
                  f"{len(inventory)} files inventoried"
                  if inventory else "zip contains no package files")
        # -- install manifest: apply_staged() refuses a staged
        # tree whose install manifest does not verify, so a zip
        # without a valid SIGNED manifest would pass every shape
        # check above and then die at apply. The coverage rule
        # is integrity.build_manifest's: every *.py file in the
        # zip (same exclusions) listed with a matching hash, and
        # nothing listed that the zip does not carry. The
        # signature covers the manifest file's EXACT bytes.
        key = public_key if public_key is not None else \
            _updater_verify.PINNED_UPDATE_PUBLIC_KEY
        manifest_name = next(
            (n for n, rel in rels.items()
             if rel == _MANIFEST_NAME), None)
        sig_name = next(
            (n for n, rel in rels.items()
             if rel == _MANIFEST_SIG_NAME), None)
        if manifest_name is None:
            check("manifest_signed", False,
                  "zip carries no install_manifest.json — "
                  "apply_staged() would refuse this zip (a "
                  "staged tree without a usable signed manifest "
                  "is refused, not applied on trust)")
        elif sig_name is None:
            check("manifest_signed", False,
                  "install_manifest.json is unsigned (no "
                  "install_manifest.json.sig) — apply_staged() "
                  "would refuse this zip")
        else:
            try:
                manifest_bytes = archive.read(manifest_name)
                sig_raw = archive.read(sig_name)
            except Exception as exc:  # noqa: BLE001
                check("manifest_signed", False,
                      f"install manifest unreadable: {exc}")
                manifest_bytes = b""
            if manifest_bytes:
                try:
                    manifest = json.loads(
                        manifest_bytes.decode("utf-8"))
                except Exception as exc:  # noqa: BLE001
                    check("manifest_signed", False,
                          "install_manifest.json is not valid "
                          f"JSON ({exc})")
                    manifest = None
                if not isinstance(manifest, dict):
                    check("manifest_signed", False,
                          "install_manifest.json is not a JSON "
                          "object")
                    files = None
                else:
                    files = manifest.get("files")
                if isinstance(manifest, dict) and \
                        manifest.get("format") != 1:
                    check("manifest_signed", False,
                          "install manifest format is "
                          f"{manifest.get('format')!r}, "
                          "expected 1")
                elif isinstance(manifest, dict) and \
                        not isinstance(files, dict):
                    check("manifest_signed", False,
                          "install_manifest.json does not "
                          "carry a 'files' map of "
                          "relpath -> sha256 hex")
                elif isinstance(manifest, dict):
                    expected = {
                        rel: digest
                        for rel, digest in inventory.items()
                        if rel.endswith(".py") and not
                        _manifest_excluded(Path(rel))}
                    problems = []
                    for rel, digest in sorted(
                            expected.items()):
                        if rel not in files:
                            problems.append(
                                "missing from manifest: "
                                f"{rel}")
                        elif files[rel] != digest:
                            problems.append(
                                f"hash mismatch: {rel}")
                    for rel in sorted(files):
                        if rel not in expected:
                            problems.append(
                                "manifest lists "
                                f"{rel} but the zip has no "
                                "such .py file")
                    if problems:
                        check("manifest_signed", False,
                              "; ".join(problems[:5]))
                    else:
                        try:
                            signature = base64.b64decode(
                                sig_raw.strip(),
                                validate=True)
                        except Exception:  # noqa: BLE001
                            signature = b""
                        if len(signature) != 64:
                            check("manifest_signed", False,
                                  "install_manifest.json.sig "
                                  "is not a 64-byte Ed25519 "
                                  "signature")
                        elif not _updater_verify.\
                                _ed25519_verify(
                                    key, manifest_bytes,
                                    signature):
                            check("manifest_signed", False,
                                  "install_manifest.json.sig "
                                  "does not verify against "
                                  "the release public key — "
                                  "a zip signed with any "
                                  "other key is not ours")
                        else:
                            check("manifest_signed", True,
                                  "install manifest signed "
                                  "and covers "
                                  f"{len(expected)} .py "
                                  "files")
        # -- version proof: core/version.py out of the zip.
        version_name = next(
            (n for n, rel in rels.items() if rel == _VERSION_REL),
            None)
        if version_name is None:
            check("version_present", False,
                  "zip carries no core/version.py")
            check("version_match", False,
                  "no version to compare")
            return record
        try:
            version_bytes = archive.read(version_name)
        except Exception as exc:  # noqa: BLE001
            check("version_present", False,
                  f"core/version.py unreadable: {exc}")
            check("version_match", False, "no version to compare")
            return record
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "version.py"
            probe.write_bytes(version_bytes)
            found = _read_version_file(probe)
        if found is None:
            check("version_present", False,
                  "core/version.py has no parseable VERSION")
            check("version_match", False, "no version to compare")
            return record
        record["version"] = found
        check("version_present", True,
              f"zip carries core/version.py ({found})")
        check("version_match", found == expected_version,
              f"zip version {found} matches {expected_version}"
              if found == expected_version else
              f"zip version is {found!r} but the expected version "
              f"is {expected_version!r} (U-15)")
    record["ok"] = all(c["ok"] for c in record["checks"])
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Pre-publish verifier for a VYUK update zip "
                    "(updates Phase 5, U-02/U-15).")
    parser.add_argument("--zip", required=True, dest="zip_path",
                        help="Update zip to verify.")
    parser.add_argument("--version",
                        help="Expected version the zip must carry "
                             "in core/version.py.")
    parser.add_argument("--manifest",
                        help="Feed-manifest JSON whose \"version\" "
                             "is the expected version (alternative "
                             "to --version; when both are given "
                             "they must agree).")
    parser.add_argument("--tree",
                        help="Tree the zip was built from — its "
                             "directory name is the package-root "
                             "name for the extractor's prefix rule.")
    parser.add_argument("--package-root-name",
                        help="Package-root name for the prefix rule "
                             "(overrides --tree).")
    parser.add_argument("--record-out",
                        help="Where to write the verification "
                             "record JSON (default: "
                             "<zip>.verify.json next to the zip).")
    parser.add_argument("--public-key",
                        help="64-hex-char Ed25519 public key the "
                             "install manifest is checked against "
                             "(dev/test only — a test keypair. "
                             "Release runs never pass this: the "
                             "default is the pinned release key).")
    args = parser.parse_args(argv)
    expected = args.version
    if args.manifest:
        try:
            manifest = json.loads(
                Path(args.manifest).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"FAIL: cannot read manifest {args.manifest}: "
                  f"{exc}", file=sys.stderr)
            return 1
        manifest_version = manifest.get("version")
        if expected is not None and \
                expected != manifest_version:
            print(f"FAIL: --version {expected!r} disagrees with "
                  f"manifest version {manifest_version!r} — "
                  "refusing to verify against two versions.",
                  file=sys.stderr)
            return 1
        expected = manifest_version
    if not expected:
        print("FAIL: no expected version — pass --version or "
              "--manifest.", file=sys.stderr)
        return 1
    if args.package_root_name:
        root_name = args.package_root_name
    elif args.tree:
        root_name = Path(args.tree).expanduser().resolve().name
    else:
        root_name = REPO_ROOT.name
    public_key = None
    if args.public_key:
        raw = args.public_key.strip()
        try:
            public_key = bytes.fromhex(raw)
        except ValueError:
            public_key = None
        if public_key is None or len(public_key) != 32:
            print("FAIL: --public-key must be 64 hex chars "
                  "(32 bytes).", file=sys.stderr)
            return 1
    zip_path = Path(args.zip_path).expanduser()
    record = verify_update_zip(zip_path, expected, root_name,
                               public_key=public_key)
    record_path = (Path(args.record_out).expanduser()
                   if args.record_out else
                   zip_path.with_suffix(".verify.json")
                   if zip_path.suffix == ".zip" else
                   Path(str(zip_path) + ".verify.json"))
    record_path.parent.mkdir(parents=True, exist_ok=True)
    record_path.write_text(json.dumps(record, indent=2,
                                      sort_keys=True),
                           encoding="utf-8")
    failed = [c for c in record["checks"] if not c["ok"]]
    if record["ok"]:
        print(f"VERIFIED: {zip_path.name} — version "
              f"{record['version']}, {record['files']} files, "
              f"sha256 {record['sha256'][:16]}… — "
              f"{len(record['checks'])} checks passed. "
              f"Record: {record_path}")
        return 0
    print(f"FAILED: {zip_path.name} — "
          + "; ".join(f"{c['name']}: {c['detail']}"
                      for c in failed)
          + f". Record: {record_path}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
