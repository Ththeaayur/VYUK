#!/bin/sh
# build_host_launcher_mac.sh — build the Mac native-messaging host
# launcher as a Mach-O universal2 binary (Mac Phase 7, Group D).
#
# The launcher is browser_extension/host_launcher_mac.c (Phase 5):
# a POSIX twin of the Windows stub. Chrome's native-messaging
# manifest has a single "path" field — one executable — so this
# stub is that executable: it reads the interpreter path from
# ~/Library/Application Support/VYUK/browser_host.json, spawns
# the frozen <app>/Contents/MacOS/vyuk -m core.browser.bridge_host
# when one sits beside it (else python3 -m core.browser.bridge_host
# from source), and relays the 4-byte length-prefixed stdio both
# ways. See browser_extension/host_launcher.README.md (Mac twin
# section) and the header comment in host_launcher_mac.c.
#
# Usage (on macOS only, from anywhere — the script finds the
# repository root from its own location):
#
#   installer/build_host_launcher_mac.sh [--install-into /path/to/VYUK.app]
#
# Without --install-into the binary is written to
# browser_extension/host_launcher (the from-source layout, and
# the file the Mac freeze spec's browser_extension datas pick
# up). With --install-into it is additionally copied to
# <app>/Contents/Resources/browser_extension/host_launcher —
# the SECOND frozen candidate in
# core/browser/install_register.py: darwin_launcher_path (the
# first is Contents/Frameworks/_internal/browser_extension/
# host_launcher, where the spec's datas land it; the third is
# Contents/MacOS/browser_extension/host_launcher). Any of the
# three resolves — the copy exists for workflows that move the
# directory out of _internal, the way the Windows workflow does.
# The script verifies the result with `lipo -archs` (both arm64
# and x86_64 must be present, D-MAC-2 universal2) and `file`,
# and fails loudly if either check fails.
#
# The Mach-O binary itself can ONLY be built on a Mac: clang's
# -arch arm64 -arch x86_64 produces Mach-O slices, and there is
# no cross path from Linux. On any other platform this script
# refuses in plain words and produces nothing — it never emits
# a Linux binary under the Mac name. The relay logic is proven
# on Linux instead: the Phase 5 tests compile the same source
# with cc and run the echo / frozen-layout / framing tests
# (tests/test_mac_phase5_browser.py, TestMacHostLauncher).
#
# $0: clang, lipo, codesign and hdiutil all ship with the Xcode
# command-line tools — no paid tooling, no Developer Program.
set -eu

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$SCRIPT_DIR")"
SRC="$ROOT/browser_extension/host_launcher_mac.c"
OUT="$ROOT/browser_extension/host_launcher"
INSTALL_INTO=""

while [ $# -gt 0 ]; do
    case "$1" in
        --install-into)
            [ $# -ge 2 ] || { echo "ERROR: --install-into needs a path to a .app" >&2; exit 1; }
            INSTALL_INTO="$2"
            shift 2
            ;;
        -h|--help)
            echo "Usage: $0 [--install-into /path/to/VYUK.app]"
            echo "Builds browser_extension/host_launcher as a Mach-O universal2 binary (macOS only)."
            exit 0
            ;;
        *)
            echo "ERROR: unknown argument: $1" >&2
            echo "Usage: $0 [--install-into /path/to/VYUK.app]" >&2
            exit 1
            ;;
    esac
done

# --- Platform gate: macOS only, in plain words. -------------------
if [ "$(uname -s)" != "Darwin" ]; then
    echo "ERROR: build_host_launcher_mac.sh builds a macOS (Mach-O) binary" >&2
    echo "and can only run on a Mac. You are on $(uname -s), so no binary" >&2
    echo "was produced — a Linux binary must never stand in for the Mac" >&2
    echo "host launcher." >&2
    echo "To check the launcher's relay logic on this machine instead, run:" >&2
    echo "  python3 -m pytest tests/test_mac_phase5_browser.py -k launcher" >&2
    echo "(those tests compile the same C source with cc and exercise" >&2
    echo "the echo, frozen-layout and framing behaviour on Linux.)" >&2
    exit 1
fi

command -v clang >/dev/null 2>&1 || {
    echo "ERROR: clang not found. Install the Xcode command-line tools:" >&2
    echo "  xcode-select --install" >&2
    exit 1
}
command -v lipo >/dev/null 2>&1 || {
    echo "ERROR: lipo not found (Xcode command-line tools incomplete)." >&2
    exit 1
}

[ -f "$SRC" ] || {
    echo "ERROR: launcher source not found at $SRC" >&2
    exit 1
}

# --- Build: universal2, exactly as the README documents. ----------
# (README: clang -O2 -arch arm64 -arch x86_64 -o host_launcher
#  host_launcher_mac.c — run from browser_extension/.)
clang -O2 -arch arm64 -arch x86_64 -o "$OUT" "$SRC"
chmod 0755 "$OUT"

# --- Verify: both slices present, and really Mach-O. --------------
ARCHES="$(lipo -archs "$OUT")"
# lipo prints the arches space-separated; both must be there.
echo "$ARCHES" | grep -q "arm64" || {
    echo "ERROR: built launcher is missing the arm64 slice (lipo -archs: $ARCHES)" >&2
    exit 1
}
echo "$ARCHES" | grep -q "x86_64" || {
    echo "ERROR: built launcher is missing the x86_64 slice (lipo -archs: $ARCHES)" >&2
    exit 1
}
FILE_OUT="$(file -b "$OUT")"
case "$FILE_OUT" in
    *"Mach-O universal binary"*) ;;
    *)
        echo "ERROR: built launcher is not a Mach-O universal binary: $FILE_OUT" >&2
        exit 1
        ;;
esac
echo "Built $OUT"
echo "  lipo -archs: $ARCHES"
echo "  file: $FILE_OUT"

# --- Optional: place it where the manifest points at. ------------
if [ -n "$INSTALL_INTO" ]; then
    case "$INSTALL_INTO" in
        *.app) ;;
        *)
            echo "ERROR: --install-into expects a .app path, got: $INSTALL_INTO" >&2
            exit 1
            ;;
    esac
    DEST_DIR="$INSTALL_INTO/Contents/Resources/browser_extension"
    mkdir -p "$DEST_DIR"
    cp "$OUT" "$DEST_DIR/host_launcher"
    chmod 0755 "$DEST_DIR/host_launcher"
    INST_ARCHES="$(lipo -archs "$DEST_DIR/host_launcher")"
    echo "$INST_ARCHES" | grep -q "arm64" && echo "$INST_ARCHES" | grep -q "x86_64" || {
        echo "ERROR: installed launcher lost a slice (lipo -archs: $INST_ARCHES)" >&2
        exit 1
    }
    echo "Installed to $DEST_DIR/host_launcher (lipo -archs: $INST_ARCHES)"
    # The frozen binary the launcher spawns lives beside it; its
    # absence is a staging problem, not a launcher problem — warn,
    # do not fail, so the script stays usable before the freeze.
    if [ ! -x "$INSTALL_INTO/Contents/MacOS/vyuk" ]; then
        echo "WARNING: $INSTALL_INTO/Contents/MacOS/vyuk is not present/executable yet —" >&2
        echo "the launcher will fall back to python3 until the freeze lands." >&2
    fi
    echo "Manifest path (see core/browser/install_register.py darwin_launcher_path):"
    echo "  $DEST_DIR/host_launcher"
fi
