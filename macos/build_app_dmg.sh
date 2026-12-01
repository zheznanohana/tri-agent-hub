#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
BRIDGE_DIR="$(dirname "$SCRIPT_DIR")"
HUB_DIR="$(dirname "$BRIDGE_DIR")"
APP_NAME="AI Hub 协同台.app"
INSTALL_DIR="$HOME/Applications"
DIST_DIR="$BRIDGE_DIR/dist"
STAGE_DIR="$(mktemp -d /tmp/aihub-dmg-XXXXXX)"
SKIP_FRONTEND=0
if [[ "${1:-}" == "--skip-frontend-build" ]]; then
  SKIP_FRONTEND=1
  shift
fi
ICON_SRC="${1:-$SCRIPT_DIR/AppIcon.jpg}"

trap 'rm -rf "$STAGE_DIR"' EXIT

mkdir -p "$INSTALL_DIR" "$DIST_DIR"

# 1. Build frontend dist if needed
if [[ "$SKIP_FRONTEND" -eq 0 ]]; then
  npm --prefix "$BRIDGE_DIR/frontend" run build
fi

if [[ -d "/Applications/Xcode.app/Contents/Developer" ]]; then
  export DEVELOPER_DIR="/Applications/Xcode.app/Contents/Developer"
fi
SDK_PATH="$(xcrun --show-sdk-path)"

# 2. Generate squircle PNG -> AppIcon.icns
SQUIRCLE_PNG="$STAGE_DIR/AppIcon-1024.png"
ICONSET_DIR="$STAGE_DIR/AppIcon.iconset"
mkdir -p "$ICONSET_DIR"
mkdir -p /tmp/swift-module-cache
xcrun swift -sdk "$SDK_PATH" -module-cache-path /tmp/swift-module-cache "$SCRIPT_DIR/make_squircle_png.swift" "$ICON_SRC" "$SQUIRCLE_PNG"

for sz in 16 32 128 256 512; do
  sips -s format png -z "$sz" "$sz" "$SQUIRCLE_PNG" --out "$ICONSET_DIR/icon_${sz}x${sz}.png" >/dev/null
  dbl=$((sz * 2))
  sips -s format png -z "$dbl" "$dbl" "$SQUIRCLE_PNG" --out "$ICONSET_DIR/icon_${sz}x${sz}@2x.png" >/dev/null
done

ICNS_PATH="$STAGE_DIR/AppIcon.icns"
iconutil -c icns "$ICONSET_DIR" -o "$ICNS_PATH"

# 3. Assemble .app bundle
APP_OUT="$INSTALL_DIR/$APP_NAME"
rm -rf "$APP_OUT"
mkdir -p "$APP_OUT/Contents/MacOS" "$APP_OUT/Contents/Resources"
cp "$SCRIPT_DIR/Info.plist" "$APP_OUT/Contents/Info.plist"
cp "$ICNS_PATH" "$APP_OUT/Contents/Resources/AppIcon.icns"

xcrun swiftc -O -sdk "$SDK_PATH" -module-cache-path /tmp/swift-module-cache \
  -framework Cocoa \
  -framework WebKit \
  -framework UserNotifications \
  "$SCRIPT_DIR/AIHubApp.swift" \
  -o "$APP_OUT/Contents/MacOS/AIHubApp"

codesign --force --deep --sign - "$APP_OUT" >/dev/null 2>&1 || true

# 4. Package .dmg
DMG_SRC="$STAGE_DIR/dmg_root"
mkdir -p "$DMG_SRC"
cp -R "$APP_OUT" "$DMG_SRC/$APP_NAME"
ln -s /Applications "$DMG_SRC/Applications"

DMG_PATH="$DIST_DIR/AI-Hub-协同台.dmg"
rm -f "$DMG_PATH"
hdiutil create -volname "AI Hub 协同台" -srcfolder "$DMG_SRC" -ov -format UDZO "$DMG_PATH" >/dev/null
hdiutil verify "$DMG_PATH"

echo "Installed app: $APP_OUT"
echo "Built DMG:     $DMG_PATH"
