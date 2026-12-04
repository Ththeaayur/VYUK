#!/usr/bin/env python3
"""Build-time helper for the VYUK browser host (Phase 3).

Two jobs, both stdlib-only, both run on the build machine —
never at runtime, never in the shipped app:

1. ``--strip-key``: produce a store manifest from the dev
   ``browser_extension/manifest.json`` by removing the pinned
   dev ``"key"`` (unpacked/dev installs only). The store assigns
   the extension id at first publish; shipping the dev key to a
   store would make the store id not match it.
2. Write the native-messaging host manifest
   (``com.vyuk.browser_host.json``) with the store-assigned
   extension id(s) in ``allowed_origins`` — the chicken-and-egg
   step from ``browser_extension/store/README.md``. With
   ``--register`` it also calls ``register_browser_host`` so the
   registry keys point at the fresh manifest.

Examples (from the tree root)::

    python browser_extension/store/build-host-manifest.py --strip-key \\
        --manifest-in browser_extension/manifest.json \\
        --manifest-out browser_extension/store/manifest.chrome-store.json

    python browser_extension/store/build-host-manifest.py \\
        --chrome-id abcdefghijklmnopqrstuvwxyzabcdef \\
        --edge-id abcdefghijklmnopqrstuvwxyzabcdef \\
        --out browser_extension/com.vyuk.browser_host.json --register
"""

import argparse
import json
import sys
from pathlib import Path

HOST_NAME = "com.vyuk.browser_host"


def strip_key(manifest_in: Path, manifest_out: Path) -> dict:
    """Copy a manifest minus the dev ``"key"`` (store build)."""
    data = json.loads(manifest_in.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{manifest_in} is not a JSON object")
    data.pop("key", None)
    manifest_out.parent.mkdir(parents=True, exist_ok=True)
    manifest_out.write_text(json.dumps(data, indent=2) + "\n",
                            encoding="utf-8")
    return data


def build_host_manifest(chrome_id=None, edge_id=None, firefox_id=None,
                        launcher_path=None, out=None):
    """The host manifest dict. Chrome/Edge ids go in
    ``allowed_origins`` as ``chrome-extension://<id>/``; the
    Firefox id goes in as ``moz-extension://<id>/``. At least
    one id is required — a manifest with no allowed origin
    accepts no extension."""
    origins = []
    for ext_id in (chrome_id, edge_id):
        if ext_id:
            origins.append(f"chrome-extension://{ext_id}/")
    if firefox_id:
        origins.append(f"moz-extension://{firefox_id}/")
    if not origins:
        raise ValueError(
            "no extension id given — pass --chrome-id and/or "
            "--edge-id and/or --firefox-id (the store-assigned id, "
            "known only after first publish)")
    manifest = {
        "name": HOST_NAME,
        "description": "VYUK browser host (native messaging)",
        "path": str(launcher_path or "host_launcher.exe"),
        "type": "stdio",
        "allowed_origins": origins,
    }
    if out is not None:
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(manifest, indent=2) + "\n",
                       encoding="utf-8")
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="VYUK browser host build helper (Phase 3)")
    parser.add_argument("--strip-key", action="store_true",
                        help="produce a store manifest without the dev key")
    parser.add_argument("--manifest-in", type=Path, default=None)
    parser.add_argument("--manifest-out", type=Path, default=None)
    parser.add_argument("--chrome-id", default=None)
    parser.add_argument("--edge-id", default=None)
    parser.add_argument("--firefox-id", default=None)
    parser.add_argument("--launcher", default=None,
                        help="launcher exe path baked into the host manifest")
    parser.add_argument("--out", type=Path, default=None,
                        help="where to write com.vyuk.browser_host.json")
    parser.add_argument("--register", action="store_true",
                        help="also call register_browser_host (Windows only)")
    args = parser.parse_args(argv)
    if args.strip_key:
        if args.manifest_in is None or args.manifest_out is None:
            parser.error("--strip-key needs --manifest-in and --manifest-out")
        strip_key(args.manifest_in, args.manifest_out)
        print(f"wrote {args.manifest_out} (dev key stripped)")
    if args.out is not None or args.register:
        out = args.out
        manifest = build_host_manifest(
            chrome_id=args.chrome_id, edge_id=args.edge_id,
            firefox_id=args.firefox_id,
            launcher_path=args.launcher, out=out)
        if out is not None:
            print(f"wrote {out} with origins {manifest['allowed_origins']}")
        if args.register:
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
            from core.browser.install_register import register_browser_host
            # Tier 5 C-H6: pass ALL known ids, not just chrome-or-edge —
            # the old single-id call rewrote a multi-id manifest down
            # to one id. register_browser_host itself resolves any
            # ids left as None from the shipped config + dev key.
            ok, message = register_browser_host(
                extension_ids={"chrome": args.chrome_id,
                               "edge": args.edge_id,
                               "firefox": args.firefox_id},
                manifest_dir=out.parent if out is not None else None)
            print(f"register_browser_host: ok={ok} {message}")
            return 0 if ok else 1
    if not args.strip_key and args.out is None and not args.register:
        parser.error("nothing to do — pass --strip-key or --out/--register")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
