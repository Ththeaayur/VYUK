"""Staged-manifest verification — split from updater.py (B24)."""
from __future__ import annotations

import json
from pathlib import Path
from .updater_paths import _MANIFEST_NAME, _read_state_text
from .updater_protect import _is_protected_rel


def _read_manifest_map(root: Path) -> dict | None:
    """The {rel: sha} files map of the signed install manifest at
    `root`, or None when the manifest is missing, unreadable, or
    malformed. Never raises. The signature itself is NOT checked
    here: for a staged tree it is checked by
    _verify_staged_manifest before any live change; for the live
    tree the manifest is only a removal baseline, and a live
    manifest that fails verification is already reported loudly
    by integrity.check_and_log at startup."""
    try:
        def _no_duplicates(pairs):
            seen = set()
            out = {}
            for key, value in pairs:
                if key in seen:
                    raise ValueError("duplicate manifest key")
                seen.add(key)
                out[key] = value
            return out

        manifest = json.loads(_read_state_text(
            root / _MANIFEST_NAME, 4 * 1024 * 1024),
            object_pairs_hook=_no_duplicates)
    except Exception:  # noqa: BLE001 — missing/unreadable = no map
        return None
    files = manifest.get("files") if isinstance(manifest, dict) \
        else None
    if not isinstance(files, dict) or len(files) > 20000:
        return None
    if not all(isinstance(k, str) and 0 < len(k) <= 512
               and "\\" not in k
               and not k.startswith("/")
               and all(part not in ("", ".", "..")
                       for part in k.split("/"))
               and k.split("/")[0].lower() != "data"
               and not _is_protected_rel(k)
               and isinstance(v, str) and len(v) == 64
               and all(c in "0123456789abcdef"
                       for c in v.lower())
               for k, v in files.items()):
        return None
    if len({k.lower() for k in files}) != len(files):
        return None
    return {k: v.lower() for k, v in files.items()}


def _verify_staged_manifest(tree: Path) -> str | None:
    """None when the staged tree's signed install manifest verifies
    (signature over the exact manifest bytes + every
    manifest-listed file present with a matching hash), else a
    plain-words problem. Runs BEFORE any live file changes. A
    staged tree without a usable signed manifest is refused, not
    applied on trust: every release zip we ship carries the
    manifest + signature, so a missing one means the payload is
    not one of ours. The integrity import is lazy so this module
    keeps its import order at startup (main.py imports the
    updater before QApplication exists)."""
    try:
        from .integrity import verify_install_tree
    except Exception as exc:  # noqa: BLE001
        return ("staged manifest could not be verified "
                f"(integrity module unavailable: {exc})")
    try:
        result = verify_install_tree(tree)
    except Exception as exc:  # noqa: BLE001 — verify never raises,
        # but a failure here must still refuse the update, not pass it
        return f"staged manifest verification failed: {exc}"
    if not isinstance(result, dict):
        return "staged install manifest does not verify"
    if result.get("ok") is True:
        return None
    problems = result.get("problems")
    if not isinstance(problems, list) or not problems:
        problems = ["unknown verification failure"]
    return ("staged install manifest does not verify: " +
            "; ".join(str(p)[:300] for p in problems[:3]))
