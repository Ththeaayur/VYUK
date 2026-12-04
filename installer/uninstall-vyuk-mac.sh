#!/bin/sh
# uninstall-vyuk-mac.sh — Terminal uninstall for VYUK on macOS.
#
# The same two steps as the in-app "Uninstall VYUK…" action
# (core/health/uninstaller_mac.py), mirroring PF-24
# (installer/vyuk.iss): drag-to-Trash is the uninstall, and data
# is deleted ONLY on an explicit choice — the default is KEEP.
#
#   sh uninstall-vyuk-mac.sh                 # remove the app, keep data
#   sh uninstall-vyuk-mac.sh --delete-data   # remove the app AND the data
#   sh uninstall-vyuk-mac.sh --app ~/Applications/VYUK.app
#
# Steps: quit VYUK if it is running, move the .app to the Trash
# via Finder (never `rm -rf` on the bundle), optionally delete
# ~/Library/Application Support/VYUK/ (only with --delete-data,
# and only when it resolves to exactly that path), and remove the
# per-user registrations (launchd autostart plist, browser-host
# manifests, launcher config) best-effort. A later reinstall over
# a kept data dir finds history, settings and voices where they
# were left.
#
# UNVERIFIED on a real Mac (no Mac available): the osascript
# Trash move and the quit step have never run outside a design
# review. If Finder refuses the move, the script says so and
# leaves the app in place — drag it to the Trash by hand.

set -u

APP="/Applications/VYUK.app"
DELETE_DATA=0

usage() {
    echo "Usage: sh uninstall-vyuk-mac.sh [--app PATH] [--delete-data]"
    echo "  --app PATH      the VYUK.app to remove (default /Applications/VYUK.app)"
    echo "  --delete-data   also delete ~/Library/Application Support/VYUK/"
    echo "                  (history, settings, voices, logs). Default: keep it."
}

while [ $# -gt 0 ]; do
    case "$1" in
        --app)
            [ $# -ge 2 ] || { echo "error: --app needs a path"; usage; exit 2; }
            APP="$2"; shift 2 ;;
        --delete-data)
            DELETE_DATA=1; shift ;;
        -h|--help)
            usage; exit 0 ;;
        *)
            echo "error: unknown option: $1"; usage; exit 2 ;;
    esac
done

DATA_DIR="$HOME/Library/Application Support/VYUK"
PLIST="$HOME/Library/LaunchAgents/com.vyuk.plist"
HOST="com.vyuk.browser_host.json"
APP_SUPPORT="$HOME/Library/Application Support"

# 1) The bundle must exist, be a directory, and end in .app.
case "$APP" in
    *.app) ;;
    *) echo "error: $APP is not a .app bundle — refusing to uninstall"; exit 1 ;;
esac
[ -d "$APP" ] || { echo "error: no VYUK.app found at $APP"; echo "Pass its location with --app, or drag it to the Trash by hand."; exit 1; }

# 2) Quit VYUK if it is running, so the bundle is not in use.
osascript -e 'tell application "VYUK" to quit' >/dev/null 2>&1 || true
sleep 2

# 3) Move the .app to the Trash via Finder — never rm -rf the bundle.
if ! osascript -e "tell application \"Finder\" to move POSIX file \"$APP\" to trash" >/dev/null 2>&1; then
    echo "error: Finder could not move $APP to the Trash."
    echo "Drag VYUK.app to the Trash by hand; your data was not touched."
    exit 1
fi
echo "Moved $APP to the Trash."

# 4) Data: only on the explicit --delete-data choice, and only
# when the dir resolves to exactly the VYUK data dir.
if [ "$DELETE_DATA" -eq 1 ]; then
    RESOLVED="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$DATA_DIR" 2>/dev/null || echo "")"
    EXPECTED="$HOME/Library/Application Support/VYUK"
    if [ -n "$RESOLVED" ] && [ "$RESOLVED" = "$EXPECTED" ] && [ -d "$DATA_DIR" ]; then
        rm -rf -- "$DATA_DIR"
        echo "Deleted $DATA_DIR (history, settings, voices, logs)."
    elif [ -d "$DATA_DIR" ]; then
        echo "error: refusing to delete data — $DATA_DIR is not where it should be; nothing was deleted."
        exit 1
    else
        echo "No VYUK data folder found; nothing to delete."
    fi
else
    echo "Kept $DATA_DIR — a later reinstall finds your data where you left it."
fi

# 5) Per-user registrations, best-effort, exact paths only.
rm -f -- "$PLIST"
rm -f -- "$APP_SUPPORT/Google/Chrome/NativeMessagingHosts/$HOST"
rm -f -- "$APP_SUPPORT/Microsoft Edge/NativeMessagingHosts/$HOST"
rm -f -- "$APP_SUPPORT/Mozilla/NativeMessagingHosts/$HOST"
rm -f -- "$APP_SUPPORT/VYUK/browser_host.json"

echo "VYUK is uninstalled."
