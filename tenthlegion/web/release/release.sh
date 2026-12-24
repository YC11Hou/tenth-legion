#!/bin/bash
# SPDX-License-Identifier: MIT
# Archive the iPhone app (with its notification extension), sign it automatically with the App Store Connect API key,
# and upload it to TestFlight (README.md 4). Needs the paid developer account and the "apple" block of config.local.json.
# release.sh archive + export + upload
# release.sh --archive unsigned device archive only (no account needed): proves the Release build compiles for iphoneos
# Both build the public variant (TENTHLEGION_IOS_PUBLIC=1: own front end, onboarding, no address of this Mac; README.md 6).
# The owner's own TestFlight build (autoupdate.py) passes TENTHLEGION_IOS_PUBLIC=0 and keeps its pages from the Mac.
# The public build comes from the exported tree with TENTHLEGION_STORE_DIR = the store folder of the private repository, and
# is refused unless its name is the public one in every language (store/name_check.py; README.md 4.2).
# Exit 2 = a setup step is missing, and it says which.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TENTHLEGION="$(cd "$HERE/../.." && pwd)"
OUT="$TENTHLEGION/state/ios-release"
STORE="${TENTHLEGION_STORE_DIR:-$HERE/store}"
PY=/Library/Developer/CommandLineTools/usr/bin/python3
missing() { echo "release: $1" >&2; exit 2; }
export DEVELOPER_DIR="${DEVELOPER_DIR:-/Applications/Xcode.app/Contents/Developer}"

conf() { "$PY" -c "import json,sys;a=json.load(open('$TENTHLEGION/config.local.json')).get('apple',{});print(a.get(sys.argv[1],''))" "$1" 2>/dev/null || true; }
PREFIX="$(conf bundle_prefix)"
[ -n "$PREFIX" ] || missing "apple.bundle_prefix is not set in tenthlegion/config.local.json (README.md 3)"
BUNDLE="$PREFIX.tenthlegion"
export TENTHLEGION_IOS_PUBLIC="${TENTHLEGION_IOS_PUBLIC:-1}"
export TENTHLEGION_DEMO_PAIRING="$(conf demo_pairing)"     # the demo Base's pairing link, git-ignored config; empty = no demo button
BUILD_NO="$(date -u +%Y%m%d%H%M)"     # TestFlight needs a new, increasing build number per upload

if [ "${1:-}" = "--archive" ]; then
  TENTHLEGION_IOS_BUNDLE="$BUNDLE" TENTHLEGION_IOS_ENTITLEMENTS=1 TENTHLEGION_APS_ENV=production TENTHLEGION_IOS_NOSESSION=1 \
    TENTHLEGION_IOS_BUILD="$BUILD_NO" bash "$TENTHLEGION/web/iosapp/build.sh" --project
  rm -rf "$OUT" && mkdir -p "$OUT"
  xcodebuild -quiet -project "$TENTHLEGION/state/ios-build/TenthLegion.xcodeproj" -scheme TenthLegion -configuration Release \
    -destination generic/platform=iOS -archivePath "$OUT/TenthLegion.xcarchive" CODE_SIGNING_ALLOWED=NO archive
  echo "unsigned archive: $OUT/TenthLegion.xcarchive"
  if [ "$TENTHLEGION_IOS_PUBLIC" = 1 ] && [ -f "$STORE/name_check.py" ]; then
    "$PY" "$STORE/name_check.py" --app "$OUT/TenthLegion.xcarchive" || echo "release: this build could not be uploaded under these names"
  fi
  exit 0
fi

if [ "$TENTHLEGION_IOS_PUBLIC" = 1 ]; then      # the cheap half before a long build
  [ -f "$STORE/name_check.py" ] || missing "no store folder at $STORE: set TENTHLEGION_STORE_DIR (README.md 4.2)"
  "$PY" "$STORE/name_check.py" --draft || missing "the store materials carry a wrong name (store/name_check.py)"
fi
"$PY" "$HERE/asc.py" check >/dev/null || missing "App Store Connect not configured: python3 tenthlegion/web/release/asc.py check"
TEAM="$(conf team_id)"; KEY_ID="$(conf asc_key_id)"; ISSUER="$(conf asc_issuer_id)"
KEY="$(conf asc_key_path)"; KEY="${KEY:-$TENTHLEGION/state/apple/AuthKey_$KEY_ID.p8}"
case "$KEY" in /*) ;; *) KEY="$TENTHLEGION/../$KEY" ;; esac
AUTH=(-allowProvisioningUpdates -authenticationKeyPath "$KEY" -authenticationKeyID "$KEY_ID" -authenticationKeyIssuerID "$ISSUER")

TENTHLEGION_IOS_TEAM="$TEAM" TENTHLEGION_IOS_BUNDLE="$BUNDLE" TENTHLEGION_IOS_ENTITLEMENTS=1 TENTHLEGION_APS_ENV=production \
  TENTHLEGION_IOS_NOSESSION=1 TENTHLEGION_IOS_BUILD="$BUILD_NO" bash "$TENTHLEGION/web/iosapp/build.sh" --project
rm -rf "$OUT" && mkdir -p "$OUT"
xcodebuild -quiet -project "$TENTHLEGION/state/ios-build/TenthLegion.xcodeproj" -scheme TenthLegion -configuration Release \
  -destination generic/platform=iOS -archivePath "$OUT/TenthLegion.xcarchive" "${AUTH[@]}" archive

# What strangers get passes the one privacy gate first (core/publicgate.py): the app itself and the store materials.
if [ "$TENTHLEGION_IOS_PUBLIC" = 1 ]; then
  "$PY" "$STORE/name_check.py" --app "$OUT/TenthLegion.xcarchive" --pictures \
    || missing "the app or the store materials carry a wrong name (store/name_check.py); nothing was uploaded"
  "$PY" "$TENTHLEGION/core/publicgate.py" files --slug app-store "$OUT/TenthLegion.xcarchive/Products/Applications" "$STORE" \
    || missing "the privacy gate refused the app or the store materials (README.md 6)"
fi

cat > "$OUT/ExportOptions.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>method</key><string>app-store-connect</string>
  <key>destination</key><string>upload</string>
  <key>teamID</key><string>$TEAM</string>
  <key>signingStyle</key><string>automatic</string>
  <key>uploadSymbols</key><true/>
  <key>manageAppVersionAndBuildNumber</key><false/>
</dict></plist>
EOF
xcodebuild -exportArchive -archivePath "$OUT/TenthLegion.xcarchive" -exportOptionsPlist "$OUT/ExportOptions.plist" \
  -exportPath "$OUT/export" "${AUTH[@]}"
echo "uploaded build $BUILD_NO of $BUNDLE; processing state: python3 tenthlegion/web/release/asc.py builds"
