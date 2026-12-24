#!/bin/bash
# SPDX-License-Identifier: MIT
# Build the iPhone shell and install it on the connected iPhone. Needs Xcode with an Apple ID added; a free Apple ID
# signs for 7 days, so run this again (./tenthlegionctl ios) to renew. Exit 2 = a one-time setup step is missing, and it says which.
# build.sh device build; without TENTHLEGION_IOS_ENTITLEMENTS=1 it drops push / App Group / keychain-group
# entitlements, which a free Apple ID cannot sign
# build.sh --sim unsigned simulator build (no team, no Funnel origin baked in) into state/ios-build/derived
# build.sh --sim-test unsigned Debug simulator build of the app and its XCUITest bundle (build-for-testing), prints
# the.xctestrun path (tests/33-native)
# build.sh --project stage + xcodegen only, prints the.xcodeproj path (web/release/release.sh builds from it)
# Env: TENTHLEGION_IOS_ENTITLEMENTS=1 (paid developer account), TENTHLEGION_APS_ENV=development|production (development = sandbox
# APNs for Xcode builds; TestFlight / App Store builds use production), TENTHLEGION_IOS_BUNDLE (bundle id override),
# TENTHLEGION_IOS_TEAM (team; may be empty with --project), TENTHLEGION_IOS_NOSESSION=1 (no web session token baked in),
# TENTHLEGION_IOS_BUILD (CFBundleVersion, default 1), TENTHLEGION_IOS_GATE (command run right before installing; when it fails
# nothing is installed and this exits 3: an install kills the app he may have opened meanwhile).
# TENTHLEGION_IOS_PUBLIC=1 (release.sh sets it): the App Store build. Its page files come from the bundle (bundle_front.py,
# Front.swift), it has the first-open onboarding and carries no address of this Mac; TENTHLEGION_DEMO_PAIRING = the demo
# Base's pairing link ("" hides the demo button). Off everywhere else: pages come from the Mac as always.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TENTHLEGION="$(cd "$HERE/../.." && pwd)"
BUILD="${TENTHLEGION_IOS_BUILD_DIR:-$TENTHLEGION/state/ios-build}"     # tests/33-native builds in its own folder
MODE="${1:-device}"
PUBLIC="${TENTHLEGION_IOS_PUBLIC:-0}"
missing() { echo "ios: $1" >&2; exit 2; }

# Fresh sources each run; derived/ is kept so builds are incremental.
stage() {
  mkdir -p "$BUILD"
  rm -rf "$BUILD/LinkKit" "$BUILD/UITests" "$BUILD/Assets.xcassets" "$BUILD/TenthLegion.xcodeproj"
  mkdir -p "$BUILD/Assets.xcassets/AppIcon.appiconset" "$BUILD/LinkKit" "$BUILD/UITests"
  cp "$HERE"/*.swift "$HERE/project.yml" "$HERE"/*.entitlements "$BUILD/"
  cp "$TENTHLEGION/web/linkkit/Sources/LinkKit/"*.swift "$BUILD/LinkKit/"
  [ ! -d "$HERE/UITests" ] || cp "$HERE/UITests/"*.swift "$BUILD/UITests/"     # the public tree ships without them
  cp "$TENTHLEGION/web/static/offline.html" "$BUILD/"     # cold start with the Mac offline (README 4.2.16)
  local front=(); [ "$PUBLIC" = 1 ] && front=(--public)
  OWNER_CONFIG="$TENTHLEGION/config.local.json" /usr/bin/python3 "$HERE/bundle_front.py" "$TENTHLEGION/web/static" "$BUILD/front" ${front[@]+"${front[@]}"}
  # Interface strings (Swift L, static/i18n/<lang>/native.json) and the permission prompts per device language.
  rm -rf "$BUILD/Localized"
  for lang in en zh-CN; do cp "$TENTHLEGION/web/static/i18n/$lang/native.json" "$BUILD/native-$lang.json"; done
  /usr/bin/python3 - "$TENTHLEGION/web/static/i18n" "$BUILD/Localized" <<'PY'
import json, sys
from pathlib import Path
res, out = Path(sys.argv[1]), Path(sys.argv[2])
for lang, region in (("en", "en"), ("zh-CN", "zh-Hans")):
    table = json.loads((res / lang / "native.json").read_text(encoding="utf-8"))
    esc = lambda v: v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    lines = [f'"{k.split(".", 2)[2]}" = "{esc(v)}";' for k, v in sorted(table.items()) if k.startswith("native.plist.")]
    (out / f"{region}.lproj").mkdir(parents=True, exist_ok=True)
    (out / f"{region}.lproj" / "InfoPlist.strings").write_text("\n".join(lines) + "\n", encoding="utf-8")
PY
  rsvg-convert -w 1024 -h 1024 -b '#efe9df' "$TENTHLEGION/web/static/icons/icon-ios.svg" -o "$BUILD/Assets.xcassets/AppIcon.appiconset/icon-1024.png"
  cat > "$BUILD/Assets.xcassets/AppIcon.appiconset/Contents.json" <<'EOF'
{"images":[{"filename":"icon-1024.png","idiom":"universal","platform":"ios","size":"1024x1024"}],"info":{"author":"xcode","version":1}}
EOF
  printf '{"info":{"author":"xcode","version":1}}' > "$BUILD/Assets.xcassets/Contents.json"
}

XCODE="${DEVELOPER_DIR:-/Applications/Xcode.app/Contents/Developer}"
[ -x "$XCODE/usr/bin/xcodebuild" ] || missing "Xcode is not installed: get it from the App Store, open it once, then run this again"
export DEVELOPER_DIR="$XCODE"     # per-process, so the machine-wide Command Line Tools choice stays as it is
command -v xcodegen >/dev/null || brew install xcodegen
export TENTHLEGION_APS_ENV="${TENTHLEGION_APS_ENV:-development}"
export TENTHLEGION_IOS_BUILD="${TENTHLEGION_IOS_BUILD:-1}"
export TENTHLEGION_SWIFT_FLAGS=""; [ "$PUBLIC" != 1 ] || TENTHLEGION_SWIFT_FLAGS="-DJV_PUBLIC"
export TENTHLEGION_PUBLIC="$PUBLIC" TENTHLEGION_DEMO_PAIRING="${TENTHLEGION_DEMO_PAIRING:-}"

# Funnel origin for the fallback: config web.origin, else https://<this Mac's tailnet name>; empty if neither is known.
origin() {
  [ "$PUBLIC" = 1 ] && return 0
  /usr/bin/python3 - "$TENTHLEGION" <<'PY' 2>/dev/null || true
import json, subprocess, sys
web = json.load(open(sys.argv[1] + "/config.local.json")).get("web") or {}
host = web.get("host")
if not host and not web.get("origin"):
    host = json.loads(subprocess.check_output(["tailscale", "status", "--json"]))["Self"]["DNSName"].rstrip(".")
print(web.get("origin") or "https://" + host)
PY
}

# xcodegen with the entitlement files only when TENTHLEGION_IOS_ENTITLEMENTS=1 (a free Apple ID cannot sign them).
generate() {  # team bundle origin session
  local app_ent="" notify_ent=""
  if [ "${TENTHLEGION_IOS_ENTITLEMENTS:-0}" = 1 ]; then app_ent="TenthLegion.entitlements" notify_ent="TenthLegionNotify.entitlements"; fi
  stage
  cd "$BUILD"
  TENTHLEGION_TEAM="$1" TENTHLEGION_BUNDLE="$2" TENTHLEGION_ORIGIN="$3" TENTHLEGION_SESSION="$4" \
    TENTHLEGION_APP_ENTITLEMENTS="$app_ent" TENTHLEGION_NOTIFY_ENTITLEMENTS="$notify_ent" xcodegen generate --quiet
  keepalive "$2"
}

# KeepAlive.swift: only a build that cannot have push (free Apple ID, simulator) stays running in the background to show
# its own notifications. Never the App Store / TestFlight project: audio for this purpose breaks App Review 2.5.4.
keepalive() {  # bundle
  [ "$PUBLIC" != 1 ] && [ "$MODE" != "--project" ] && [ "${TENTHLEGION_IOS_ENTITLEMENTS:-0}" != 1 ] || return 0
  plutil -replace UIBackgroundModes -json '["remote-notification","audio","fetch"]' Info.plist
  plutil -replace BGTaskSchedulerPermittedIdentifiers -json "[\"$1.refresh\"]" Info.plist
  plutil -replace JVKeepAlive -string 1 Info.plist
}

[ "$PUBLIC" != 1 ] || [ "$MODE" != device ] || missing "TENTHLEGION_IOS_PUBLIC=1 is for release.sh and the simulator, never the phone's dev install"

if [ "$MODE" = "--project" ]; then
  BUNDLE="${TENTHLEGION_IOS_BUNDLE:-}"
  [ -n "$BUNDLE" ] || missing "--project needs TENTHLEGION_IOS_BUNDLE"
  SESSION=""
  [ "$PUBLIC" = 1 ] || [ "${TENTHLEGION_IOS_NOSESSION:-0}" = 1 ] || SESSION="$("$TENTHLEGION/tenthlegionctl" web-session)"
  generate "${TENTHLEGION_IOS_TEAM:-}" "$BUNDLE" "$(origin)" "$SESSION"
  echo "$BUILD/TenthLegion.xcodeproj"
  exit 0
fi

if [ "$MODE" = "--sim" ]; then
  TENTHLEGION_IOS_ENTITLEMENTS=0 generate "" "${TENTHLEGION_IOS_BUNDLE:-local.tenthlegion.sim.app}" "" ""
  xcodebuild -quiet -project TenthLegion.xcodeproj -scheme TenthLegion -configuration Debug -sdk iphonesimulator \
    -destination 'generic/platform=iOS Simulator' -derivedDataPath derived CODE_SIGNING_ALLOWED=NO build
  echo "$BUILD/derived/Build/Products/Debug-iphonesimulator/TenthLegion.app"
  exit 0
fi

if [ "$MODE" = "--sim-test" ]; then
  TENTHLEGION_IOS_ENTITLEMENTS=0 generate "" "${TENTHLEGION_IOS_BUNDLE:-local.tenthlegion.sim.app}" "" ""
  xcodebuild -quiet -project TenthLegion.xcodeproj -scheme TenthLegion -configuration Debug -sdk iphonesimulator \
    -destination 'generic/platform=iOS Simulator' -derivedDataPath derived ARCHS=arm64 CODE_SIGNING_ALLOWED=NO build-for-testing
  ls -t derived/Build/Products/*.xctestrun | head -1 | sed "s|^|$BUILD/|"
  exit 0
fi

TEAM="${TENTHLEGION_IOS_TEAM:-$(/usr/bin/python3 -c "import json;print(json.load(open('$TENTHLEGION/config.local.json')).get('web',{}).get('ios_team',''))" 2>/dev/null || true)}"
if [ -z "$TEAM" ]; then
  TEAM="$(defaults read com.apple.dt.Xcode IDEProvisioningTeamByIdentifier 2>/dev/null | sed -n 's/.*teamID = \([A-Z0-9]\{10\}\);.*/\1/p' | head -1 || true)"
fi
[ -n "$TEAM" ] || missing "no Apple ID in Xcode: Xcode > Settings > Apple Accounts > + (a free account works), then run this again"

ORIGIN="$(origin)"
TOKEN="$("$TENTHLEGION/tenthlegionctl" web-session)"
[ -n "$TOKEN" ] || missing "tenthlegionctl web-session returned nothing: is the AI Legion service set up?"

generate "$TEAM" "${TENTHLEGION_IOS_BUNDLE:-local.tenthlegion.$(echo "$TEAM" | tr '[:upper:]' '[:lower:]').app}" "$ORIGIN" "$TOKEN"
# Build for the connected iPhone itself: a free (Personal Team) account only gets a profile for a device it has
# registered, and Xcode registers it only when it is the build destination (generic/platform=iOS fails).
# Physical iPhone only, bare UDID: the table form also lists simulators and appends " (UDID)".
DEVJSON="$(mktemp)"
xcrun devicectl list devices --json-output "$DEVJSON" >/dev/null 2>&1 || true
DEVICE="$(python3 -c "import json,sys
try: ds=json.load(open(sys.argv[1]))['result']['devices']
except Exception: ds=[]
ok=[d['hardwareProperties']['udid'] for d in ds if d.get('hardwareProperties',{}).get('reality')=='physical' and d['hardwareProperties'].get('platform')=='iOS' and d.get('connectionProperties',{}).get('pairingState')=='paired']
print(ok[0] if ok else '')" "$DEVJSON")"
rm -f "$DEVJSON"
DEST="generic/platform=iOS"; [ -n "$DEVICE" ] && DEST="id=$DEVICE"   # ${D:+..}${D:-..} doubled the id 
xcodebuild -quiet -project TenthLegion.xcodeproj -scheme TenthLegion -configuration Release -destination "$DEST" \
  -derivedDataPath derived -allowProvisioningUpdates build
APP="$BUILD/derived/Build/Products/Release-iphoneos/TenthLegion.app"
[ -n "$DEVICE" ] || missing "built $APP but no iPhone is connected: plug it in, tap Trust, turn on Developer Mode, then run this again"
if [ -n "${TENTHLEGION_IOS_GATE:-}" ] && ! eval "$TENTHLEGION_IOS_GATE"; then
  echo "ios: built $APP, not installed: the app is in front on the iPhone" >&2
  exit 3
fi
xcrun devicectl device install app --device "$DEVICE" "$APP"
cp "$APP/embedded.mobileprovision" "$BUILD/installed.mobileprovision"     # what the phone now runs on (autoupdate.py)
echo "installed AI Legion on $DEVICE (free Apple ID: first launch needs Settings > General > VPN & Device Management > Trust)"
