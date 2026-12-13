#!/usr/bin/env python3
"""Generate install_manifest.json for a VYUK tree.

Writes the canonical manifest bytes produced by
core/health/integrity.py (build_manifest + manifest_bytes) to
<root>/install_manifest.json. This tool never signs: the
detached signature is made separately with
packaging/sign_manifest.py and the offline release seed, so a
freshly generated manifest is unsigned until that step runs and
any previous .sig beside it no longer matches.

Usage:
    python packaging/gen_install_manifest.py [tree-root]

The tree root defaults to this file's parent's parent.
"""

from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path


def _load_integrity(root: Path):
    saved = {name: sys.modules.get(name) for name in (
        "voice_assistant", "voice_assistant.core",
        "voice_assistant.core.health")}
    pkg = types.ModuleType("voice_assistant")
    pkg.__path__ = [str(root)]
    sys.modules["voice_assistant"] = pkg
    core_pkg = types.ModuleType("voice_assistant.core")
    core_pkg.__path__ = [str(root / "core")]
    sys.modules["voice_assistant.core"] = core_pkg
    health_pkg = types.ModuleType("voice_assistant.core.health")
    health_pkg.__path__ = [str(root / "core" / "health")]
    sys.modules["voice_assistant.core.health"] = health_pkg
    try:
        return importlib.import_module(
            "voice_assistant.core.health.integrity")
    finally:
        for name in list(sys.modules):
            if name == "voice_assistant" or name.startswith(
                    "voice_assistant."):
                sys.modules.pop(name, None)
        for name, old in saved.items():
            if old is not None:
                sys.modules[name] = old


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) > 1:
        print("usage: gen_install_manifest.py [tree-root]",
              file=sys.stderr)
        return 2
    root = (Path(args[0]).resolve() if args
            else Path(__file__).resolve().parent.parent)
    integrity_path = root / "core" / "health" / "integrity.py"
    if not integrity_path.is_file():
        print(f"refusing: {integrity_path} not found - "
              f"{root} is not a VYUK tree", file=sys.stderr)
        return 2
    integrity = _load_integrity(root)
    manifest = integrity.build_manifest(root)
    data = integrity.manifest_bytes(manifest)
    target = root / integrity.MANIFEST_NAME
    target.write_bytes(data)
    print(f"wrote {target} covering "
          f"{len(manifest['files'])} files")
    print("unsigned: sign it with packaging/sign_manifest.py "
          "before shipping")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
