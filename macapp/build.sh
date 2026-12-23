#!/bin/bash
# Builds "Couch Remote.app" (native window around the remote page) and installs it in ~/Applications.
#   macapp/build.sh [SERVER_FOLDER] [PYTHON] [APP]
# ../install runs this; the app remembers which folder's server it belongs to.
set -euo pipefail
cd "$(dirname "$0")"
SERVER="${1:-$(cd .. && pwd)}"
PYTHON="${2:-$(command -v python3)}"
OUT="${3:-$HOME/Applications/Couch Remote.app}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
APP="$TMP/Couch Remote.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
swiftc -O -target "$(uname -m)-apple-macos14" -o "$APP/Contents/MacOS/Couch Remote" main.swift
cp Info.plist "$APP/Contents/Info.plist"
/usr/bin/plutil -insert ServerFolder -string "$SERVER" "$APP/Contents/Info.plist"
/usr/bin/plutil -insert ServerPython -string "$PYTHON" "$APP/Contents/Info.plist"
cp AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"
codesign --force --sign - "$APP"
rm -rf "$OUT"
mkdir -p "$(dirname "$OUT")"
mv "$APP" "$OUT"
echo "built $OUT"
