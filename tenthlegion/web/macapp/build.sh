#!/bin/bash
# SPDX-License-Identifier: MIT
# Build TenthLegion.app (native window around the local Tenth Legion page) into ~/Applications.
# The workspace path and port are written into Info.plist at build time; nothing personal lives in the source.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
WS="$(cd "$HERE/../../.." && pwd)"
PORT="$(/usr/bin/python3 -c "import json;print(json.load(open('${TENTHLEGION_HOME:-$WS/tenthlegion}/config.local.json')).get('web',{}).get('port',8787))" 2>/dev/null || echo 8787)"
MIC="$(cd "$WS/tenthlegion" && /usr/bin/python3 -c "from core import i18n; print(i18n.t('native.mac.micUsage'))" 2>/dev/null || echo "Voice input")"   # microphone prompt in the interface language
OUT="${1:-$HOME/Applications}/TenthLegion.app"
TMP="$(mktemp -d)"

mkdir -p "$TMP/TenthLegion.app/Contents/MacOS" "$TMP/TenthLegion.app/Contents/Resources" "$TMP/icon.iconset"
swiftc -O -o "$TMP/TenthLegion.app/Contents/MacOS/TenthLegion" "$HERE/main.swift" "$HERE/DragWebView.swift" "$HERE/Paste.swift" "$HERE/Downloads.swift" "$HERE/StoreTrim.swift" "$HERE/LinkClient.swift" "$HERE/BaseMenu.swift" "$HERE/Strings.swift" -framework Cocoa -framework WebKit -framework CoreImage

# Size-specific masters: the plain mark at <=32 px, the name without ink wear up to 128 px, the full mark above.
master() { if [ "$1" -le 32 ]; then echo icon-small.svg; elif [ "$1" -le 128 ]; then echo icon-mid.svg; else echo icon.svg; fi; }
for s in 16 32 128 256 512; do
  rsvg-convert -w $s -h $s "$HERE/../static/icons/$(master $s)" -o "$TMP/icon.iconset/icon_${s}x${s}.png"
  rsvg-convert -w $((s * 2)) -h $((s * 2)) "$HERE/../static/icons/$(master $((s * 2)))" -o "$TMP/icon.iconset/icon_${s}x${s}@2x.png"
done
for lang in en zh-CN; do cp "$HERE/../static/i18n/$lang/native.json" "$TMP/TenthLegion.app/Contents/Resources/native-$lang.json"; done
iconutil -c icns "$TMP/icon.iconset" -o "$TMP/TenthLegion.app/Contents/Resources/TenthLegion.icns"

cat > "$TMP/TenthLegion.app/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Tenth Legion</string>
  <key>CFBundleDisplayName</key><string>Tenth Legion</string>
  <key>CFBundleIdentifier</key><string>local.tenthlegion.app</string>
  <key>CFBundleExecutable</key><string>TenthLegion</string>
  <key>CFBundleIconFile</key><string>TenthLegion</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>$MIC</string>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
  <key>TenthLegionHome</key><string>$WS</string>${TENTHLEGION_HOME:+
  <key>TenthLegionData</key><string>$TENTHLEGION_HOME</string>}
  <key>TenthLegionPort</key><string>$PORT</string>
</dict></plist>
EOF
codesign --force --deep --sign - "$TMP/TenthLegion.app" >/dev/null
mkdir -p "$(dirname "$OUT")"
rm -rf "$OUT"
mv "$TMP/TenthLegion.app" "$OUT"
rm -rf "$TMP"
echo "built $OUT"
