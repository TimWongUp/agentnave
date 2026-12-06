#!/bin/sh
# Build the current checkout's tray as "AgentNave 预览" (a linked worktree: "AgentNave 预览 <目录名>")
# and open it beside the installed app.
# The preview reads the same data but never changes it, host configs or Skills, and never
# updates or installs (PREVIEW); only its own display settings are kept.
set -eu

[ "$(uname)" = Darwin ] || { echo "预览版目前只支持 macOS" >&2; exit 1; }

ROOT=$(cd "$(dirname "$0")/.." && pwd)
TRAY="$ROOT/apps/tray"
# One preview per worktree: a linked worktree gets its own app, named after its directory, so
# parallel sessions never replace each other's preview. The main checkout keeps the plain name.
SLOT=
if [ "$(git -C "$ROOT" rev-parse --git-dir)" != "$(git -C "$ROOT" rev-parse --git-common-dir)" ]; then
  SLOT=$(basename "$ROOT")
fi
ID=${AGENTNAVE_PREVIEW_ID:-io.github.timwongup.agentnave.preview${SLOT:+.$(printf %s "$SLOT" | tr -c 'A-Za-z0-9-' '-')}}
NAME=${AGENTNAVE_PREVIEW_NAME:-AgentNave 预览${SLOT:+ $SLOT}}
APP="$HOME/Applications/$NAME.app"
TARGET_DIR="$HOME/.cache/cargo-target-preview"
VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' "$TRAY/Cargo.toml" | head -n 1)

# Shared across worktrees to avoid duplicating ~3.7 GB per checkout, yet separate from the normal
# cargo target dir so preview flags never mix with a regular build. Optimized, as the installed
# app is: unoptimized, each page of data takes five times as long.
AGENTNAVE_PREVIEW=1 \
CARGO_PROFILE_DEV_OPT_LEVEL=2 \
TAURI_CONFIG="{\"identifier\":\"$ID\",\"productName\":\"$NAME\"}" \
CARGO_TARGET_DIR="$TARGET_DIR" \
  cargo build --manifest-path "$TRAY/Cargo.toml"

osascript -e "quit app id \"$ID\"" 2>/dev/null || true
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$TARGET_DIR/debug/agentnave-tray" "$APP/Contents/MacOS/agentnave-tray"
cp "$TRAY/icons/icon.icns" "$APP/Contents/Resources/icon.icns"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDisplayName</key><string>$NAME</string>
  <key>CFBundleName</key><string>$NAME</string>
  <key>CFBundleExecutable</key><string>agentnave-tray</string>
  <key>CFBundleIconFile</key><string>icon.icns</string>
  <key>CFBundleIdentifier</key><string>$ID</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
PLIST
# Ad-hoc signed: enough to run locally and for screenshots, not for distribution.
codesign --force --deep --sign - "$APP" >/dev/null
/bin/sh "$ROOT/scripts/open_tray.sh" "$APP"
echo "已打开 $APP"
