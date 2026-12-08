#!/bin/bash
# Builds the Laya app: ~/Applications/Laya.app with its icon, and puts it on the Desktop.
#   ./make-app.sh
# The app only starts app/mac/laya-launch.sh from this project, so everything stays here, in git: a git pull updates
# the app too (run ./make-app.sh again only if the project folder moves). Settings: laya.env.
set -eu
ROOT="$(cd "$(dirname "$0")" && pwd)"
[ "$(uname)" = "Darwin" ] || { echo "The Laya app is for macOS. Elsewhere: ./start-laya.sh"; exit 1; }
[ -f "$ROOT/laya.env" ] || cp "$ROOT/laya.env.example" "$ROOT/laya.env"
APP="$HOME/Applications/Laya.app"
mkdir -p "$HOME/Applications"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

# icon: app/mac/laya-icon.png -> laya.icns (macOS's own sips and iconutil)
SET="$(mktemp -d)/laya.iconset"; mkdir -p "$SET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$ROOT/app/mac/laya-icon.png" --out "$SET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s * 2)) $((s * 2)) "$ROOT/app/mac/laya-icon.png" --out "$SET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$SET" -o "$APP/Contents/Resources/laya.icns"

cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Laya</string>
  <key>CFBundleDisplayName</key><string>Laya</string>
  <key>CFBundleIdentifier</key><string>local.laya.desk</string>
  <key>CFBundleExecutable</key><string>Laya</string>
  <key>CFBundleIconFile</key><string>laya</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>LSUIElement</key><true/>
</dict></plist>
EOF
cat > "$APP/Contents/MacOS/Laya" <<EOF
#!/bin/bash
exec /bin/bash "$ROOT/app/mac/laya-launch.sh"
EOF
chmod +x "$APP/Contents/MacOS/Laya" "$ROOT/app/mac/laya-launch.sh"
touch "$APP"

# Desktop: a Finder alias (falls back to a link)
rm -f "$HOME/Desktop/Laya" "$HOME/Desktop/Laya.app" 2>/dev/null || true
if osascript -e "tell application \"Finder\" to make alias file to POSIX file \"$APP\" at POSIX file \"$HOME/Desktop\"" >/dev/null 2>&1; then
  osascript -e "tell application \"Finder\" to set name of alias file \"Laya.app\" of desktop to \"Laya\"" >/dev/null 2>&1 || true
else
  ln -sf "$APP" "$HOME/Desktop/Laya"
fi

echo "Laya app: $APP  (and on the Desktop)"
echo "  Double-click it: it starts Laya (the feed set in laya.env: LAYA_FEED=ib or practice) and opens the dashboard."
echo "  In the Dock too: drag Laya from ~/Applications (Finder > Go > Home > Applications) onto the Dock."
echo "  Launcher log: ~/Library/Logs/Laya/launcher.log   Settings: $ROOT/laya.env"
