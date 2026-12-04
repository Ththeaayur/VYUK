#!/usr/bin/env bash
# Build the VYUK Mac .dmg from a frozen .app — Mac Phase 7, Group B.
#
#   bash installer/build_mac_dmg.sh dist/VYUK.app installer/VYUK-6.3.0-mac.dmg
#
# Runs ONLY on macOS (hdiutil + codesign live there); on any other OS it
# refuses with a plain message and exit 2. The GitHub workflow
# (.github/workflows/build-mac-dmg.yml) calls this after the freeze,
# the .app layout verify, and the ad-hoc codesign — the .dmg is the
# release artifact, built with hdiutil (no paid tooling).
#
# What it does, in order:
#   1. Refuses when the .app is missing its binary (Contents/MacOS/vyuk)
#      — a .dmg of a broken .app helps nobody.
#   2. Checks free space BEFORE copying: the staging copy plus the
#      compressed image need roughly 2x the .app size, plus a 512 MB
#      margin. When the disk cannot hold it, it refuses with the
#      numbers (space needed vs space free) instead of half-copying
#      and failing mid-image (plan loophole L-M9).
#   3. Stages the .app beside a symlink to /Applications (the
#      drag-to-Applications layout), then hdiutil create -format UDZO.
#   4. Verifies the image (hdiutil verify) and prints its size.
#      At/over the 2 GiB GitHub Releases per-asset cap (2,147,483,648
#      bytes) it FAILS — the .dmg cannot be published as a release
#      asset. Over 1.9 GB it warns loudly; the slim target is ~800 MB.
#
# The .dmg download itself is a GitHub Release asset: if the
# download is interrupted, the browser re-downloads it and
# typically resumes where it stopped. VYUK itself downloads
# nothing to make the .dmg — the resume behaviour lives in the
# browser, and the release notes say so.
set -euo pipefail

# GitHub Releases caps a single asset at 2 GiB; warn over 1.9 GB.
MAX_DMG_BYTES=2147483648
WARN_DMG_BYTES=1900000000
# Staging copy + compressed image + margin.
SPACE_MARGIN_KB=524288

usage() {
    echo "usage: $0 <path-to-VYUK.app> <output.dmg>" >&2
    exit 2
}

if [[ "$(uname -s)" != "Darwin" ]]; then
    echo "FAIL: build_mac_dmg.sh runs only on macOS (it needs hdiutil); this machine is $(uname -s)." >&2
    echo "The Mac .dmg is built on the macos-15 GitHub runner — see .github/workflows/build-mac-dmg.yml." >&2
    exit 2
fi

APP="${1:-}"
DMG="${2:-}"
if [[ -z "$APP" || -z "$DMG" ]]; then
    usage
fi

if [[ ! -d "$APP" ]]; then
    echo "FAIL: .app not found: $APP" >&2
    exit 1
fi
if [[ ! -x "$APP/Contents/MacOS/vyuk" ]]; then
    echo "FAIL: .app is missing its binary: $APP/Contents/MacOS/vyuk" >&2
    echo "The freeze did not produce a launchable .app — refusing to wrap it in a .dmg." >&2
    exit 1
fi

# --- Free-space check (L-M9): refuse before copying, with numbers. ---
APP_KB="$(du -sk "$APP" | cut -f1)"
NEED_KB=$(( APP_KB * 2 + SPACE_MARGIN_KB ))
STAGE_DIR="$(mktemp -d "${TMPDIR:-/tmp}/vyuk-dmg.XXXXXX")"
FREE_KB="$(df -k "$STAGE_DIR" | awk 'NR==2 {print $4}')"
echo "App size: ${APP_KB} KB; space needed (2x app + 512 MB margin): ${NEED_KB} KB; free: ${FREE_KB} KB"
if [[ "$FREE_KB" -lt "$NEED_KB" ]]; then
    echo "FAIL: not enough free disk space to build the .dmg — need ${NEED_KB} KB, have ${FREE_KB} KB. Free space and re-run; nothing was copied." >&2
    rmdir "$STAGE_DIR"
    exit 1
fi

cleanup() {
    rm -rf "$STAGE_DIR"
}
trap cleanup EXIT

# --- Stage: the .app + a drag-to-Applications symlink. ---
cp -R "$APP" "$STAGE_DIR/VYUK.app"
ln -s /Applications "$STAGE_DIR/Applications"

# --- Build the image. ---
rm -f "$DMG"
hdiutil create -volname "VYUK" -srcfolder "$STAGE_DIR" -ov -format UDZO "$DMG"

# --- Verify: checksum + size gate. ---
hdiutil verify "$DMG"
SIZE="$(stat -f%z "$DMG")"
echo "DMG size: ${SIZE} bytes"
if [[ "$SIZE" -ge "$MAX_DMG_BYTES" ]]; then
    echo "FAIL: .dmg is at/over the GitHub Releases 2 GiB per-asset cap (${MAX_DMG_BYTES} bytes) — it cannot be published as a release asset. Slim the staged pack or the frozen app before releasing." >&2
    exit 1
fi
if [[ "$SIZE" -gt "$WARN_DMG_BYTES" ]]; then
    echo "WARNING: .dmg is over 1.9 GB — very close to the 2 GiB release cap; check the size before releasing."
fi
echo "DMG OK: $DMG (${SIZE} bytes)"
