#!/usr/bin/env python3
"""Sign the VYUK update feed (commercial Phase 2).

The update feed (docs/update-feed/updates.json, served from
GitHub Pages) is only trusted after its detached Ed25519
signature — fetched from "<feed>.sig", base64 — verifies against
the public key PINNED in core/health/updater_verify.py. One
offline release key signs the feed manifest, the shipped plugin
manifest and the install manifest; its public half is
84f32c05e8ab1fa68edbf1312dcbe0ff29ecea9ee7226f133203a38c9f497191.

The private seed lives OFFLINE with the owner — never in this
repo, never in CI, never in a GitHub secret. This script takes
it from a file outside the repo (--seed-file) or from the
environment (VYUK_UPDATE_SIGNING_SEED, 64 hex chars), signs the
manifest file's EXACT bytes, and writes "<manifest>.sig"
(base64, one line). It refuses to sign with any other key: the
derived public key must match the pinned key, or the signature
is one shipped builds would distrust — a wrong-key signature
is worse than no signature, so the refusal is loud. Tests and
dev-only use pass --allow-dev-key, which prints DEV-ONLY and
must never be used for a release feed.

Usage (on the release machine, after the feed manifest is
written — see docs/update-feed/README.md):

    python packaging/sign_manifest.py docs/update-feed/updates.json \\
        --seed-file /path/outside/the/repo/vyuk-update-seed.hex

New keypair (ONLY if the original seed is lost — a new key
means a pin rotation, which itself must ship inside an app
update before any feed signed with it will be trusted; see
packaging/README.md):

    python packaging/sign_manifest.py --generate-keypair

That prints a fresh seed + public key and writes NOTHING to
disk; the operator stores the seed offline. The seed is never
printed by any other command.

Stdlib only, plus core/skill_signing.py for the Ed25519
implementation (the same RFC 8032 signing the updater's
verifier checks). The importable API mirrors the out-of-tree
release kit this script replaces in-tree (public_key_from_seed,
write_signature), so the existing signing tests' shapes still
apply.
"""

from __future__ import annotations

import base64
import os
import re
import sys
from pathlib import Path

# The tree root is this file's parent's parent (packaging/ lives
# at the tree root); core/ is importable from there. Direct
# execution (python packaging/sign_manifest.py ...) needs the
# bootstrap; `python -m` / test imports do not.
_TREE_ROOT = Path(__file__).resolve().parent.parent
if str(_TREE_ROOT) not in sys.path:
    sys.path.insert(0, str(_TREE_ROOT))

try:
    from core.skill_signing import public_key_from_seed as _pub_from_seed
    from core.skill_signing import sign_message as _sign_message
except Exception:  # noqa: BLE001 — loud refusal below, not a guess
    _pub_from_seed = None
    _sign_message = None

_PINNED_RE = re.compile(
    r'UPDATE_FEED_PUBLIC_KEY_HEX\s*=\s*\\\s*\n\s*"([0-9a-f]{64})"')


def pinned_public_key() -> bytes:
    """The release public key pinned in core/health/updater_verify.py."""
    text = (_TREE_ROOT / "core" / "health" / "updater_verify.py").read_text(
        encoding="utf-8")
    match = _PINNED_RE.search(text)
    if match is None:
        raise RuntimeError(
            "pinned update-feed public key not found in "
            "core/health/updater_verify.py")
    return bytes.fromhex(match.group(1))


def public_key_from_seed(seed: bytes) -> bytes:
    """The 32-byte Ed25519 public key for a 32-byte seed."""
    if _pub_from_seed is None:
        raise RuntimeError("core.skill_signing could not be imported")
    return _pub_from_seed(seed)


def sign_bytes(seed: bytes, data: bytes) -> bytes:
    """RFC 8032 detached signature (64 bytes) over exact bytes."""
    if _sign_message is None:
        raise RuntimeError("core.skill_signing could not be imported")
    return _sign_message(seed, data)


def write_signature(manifest_path: str | Path, seed: bytes) -> Path:
    """Signs the manifest file's EXACT bytes and writes the base64
    detached signature to "<manifest>.sig". Returns the .sig path.
    No key check here — the CLI enforces the pinned-key guard;
    library callers (tests) pass their own ephemeral seeds."""
    target = Path(manifest_path)
    data = target.read_bytes()
    signature = sign_bytes(seed, data)
    # with_suffix replaces only the LAST suffix: "updates.json"
    # -> "updates.json.sig", "feed" -> "feed.sig".
    sig_path = target.with_suffix(target.suffix + ".sig") \
        if target.suffix else Path(str(target) + ".sig")
    sig_path.write_text(base64.b64encode(signature).decode("ascii") + "\n",
                        encoding="utf-8")
    return sig_path


def _read_seed(seed_file: str | None) -> bytes:
    """The 32-byte seed from --seed-file or the environment.
    The value is never printed, logged or returned in an error."""
    raw = ""
    if seed_file:
        raw = Path(seed_file).read_text(encoding="utf-8").strip()
    else:
        raw = (os.environ.get("VYUK_UPDATE_SIGNING_SEED") or "").strip()
    if not raw:
        raise SystemExit(
            "no update-feed signing seed: pass --seed-file "
            "/path/outside/the/repo/vyuk-update-seed.hex or set "
            "VYUK_UPDATE_SIGNING_SEED (64 hex chars). The seed lives "
            "offline with the owner — never in the repo or CI.")
    if len(raw) != 64:
        raise SystemExit(
            "signing seed must be 64 hex chars (32 bytes); got "
            f"{len(raw)} characters. Check the seed file — the value "
            "itself is never printed.")
    try:
        return bytes.fromhex(raw)
    except ValueError:
        raise SystemExit(
            "signing seed is not valid hex — check the seed file "
            "(the value itself is never printed).")


def _generate_keypair() -> int:
    seed = os.urandom(32)
    public = public_key_from_seed(seed)
    print("New Ed25519 update-feed keypair (generated in memory, "
          "written NOWHERE).")
    print(f"seed (hex, 32 bytes — store OFFLINE, never commit): "
          f"{seed.hex()}")
    print(f"public key (hex — this is what gets pinned): "
          f"{public.hex()}")
    print("WARNING: a new key is only usable after its public half "
          "is pinned in core/health/updater_verify.py AND shipped "
          "inside an app update — builds in the field distrust "
          "every feed signed with it until then. If the original "
          "seed still exists, use that instead; generate a new "
          "keypair only when it is lost. See packaging/README.md.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--generate-keypair" in args:
        return _generate_keypair()
    if _pub_from_seed is None or _sign_message is None:
        print("FAIL: core.skill_signing could not be imported — "
              "run from the tree root.", file=sys.stderr)
        return 1
    positional = [a for a in args if not a.startswith("--")]
    seed_file = None
    if "--seed-file" in args:
        idx = args.index("--seed-file")
        if idx + 1 >= len(args):
            print("FAIL: --seed-file needs a path.", file=sys.stderr)
            return 1
        seed_file = args[idx + 1]
    allow_dev = "--allow-dev-key" in args
    if not positional:
        print("usage: python packaging/sign_manifest.py "
              "<manifest.json> [--seed-file PATH] [--allow-dev-key]",
              file=sys.stderr)
        print("   or: python packaging/sign_manifest.py --generate-keypair",
              file=sys.stderr)
        return 1
    manifest_path = Path(positional[0])
    if not manifest_path.is_file():
        print(f"FAIL: manifest not found: {manifest_path}", file=sys.stderr)
        return 1
    try:
        seed = _read_seed(seed_file)
    except SystemExit as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    public = public_key_from_seed(seed)
    pinned = pinned_public_key()
    if public != pinned and not allow_dev:
        print("REFUSED: the seed's public key "
              f"({public.hex()[:8]}…) does not match the pinned "
              f"release key ({pinned.hex()[:8]}…). A feed signed "
              "with this key would be distrusted by every shipped "
              "build — refusing rather than shipping an untrusted "
              "feed. Use the offline release seed. (Tests may pass "
              "--allow-dev-key; a release feed must never.)",
              file=sys.stderr)
        return 2
    if public != pinned:
        print("DEV-ONLY: signing with a non-pinned key "
              f"({public.hex()[:8]}…). This signature will NOT "
              "verify against shipped builds — never publish it "
              "as the release feed.")
    sig_path = write_signature(manifest_path, seed)
    print(f"Signed {manifest_path} -> {sig_path}")
    print(f"public key hex: {public.hex()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
