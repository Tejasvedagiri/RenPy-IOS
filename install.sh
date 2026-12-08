#!/bin/bash
# Builds RenPy Player and (re)installs it on every connected iPhone and iPad, without
# Xcode's UI, then copies the repo's games/ folder into the app's storage on each device
# (scripts/push_games.sh; only new or changed files are sent), then shares saves between
# the devices (scripts/sync_saves.py).
# Installing over the existing app keeps its Documents (saves and games).
#
#   ./install.sh               # build, install, push games and launch
#   ./install.sh --no-launch   # don't launch
#   ./install.sh --no-games    # app only, don't push games
#   ./install.sh --games-only  # push games only, don't build or install
#   ./install.sh --no-saves    # don't sync saves between devices
#
# Environment:
#   DEVICE         Device name or UDID (default: every paired, reachable iPhone and iPad)
#   CONFIGURATION  Debug or Release (default Release)

set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
PROJECT="$ROOT/ios/RenPyPlayer"
DERIVED="$ROOT/.cache/DerivedData"
CONFIGURATION="${CONFIGURATION:-Release}"
DEVICE="${DEVICE:-}"
LAUNCH=1
APP_STEP=1
GAMES_STEP=1
SAVES_STEP=1

for arg in "$@"; do
    case "$arg" in
        --no-launch) LAUNCH=0 ;;
        --no-games) GAMES_STEP=0 ;;
        --games-only) APP_STEP=0 ;;
        --no-saves) SAVES_STEP=0 ;;
        *) echo "Unknown option: $arg" >&2; exit 1 ;;
    esac
done

if [ ! -d "$PROJECT" ]; then
    echo "==> $PROJECT is missing; running setup.sh"
    "$ROOT/scripts/setup.sh"
fi

if [ -n "$DEVICE" ]; then
    UDIDS="$("$ROOT/scripts/device_udid.sh" "$DEVICE")"
else
    UDIDS="$("$ROOT/scripts/device_udid.sh" --all)"
fi
PRODUCTS="$DERIVED/Build/Products/$CONFIGURATION-iphoneos"

if [ "$APP_STEP" = 1 ]; then
    # Older builds copied games/ into the app. Start from a clean app so they're not left in it.
    for app in "$PRODUCTS"/*.app; do
        if [ -d "$app/games" ]; then
            echo "==> Removing old build that had games inside the app"
            rm -rf "$app"
        fi
    done
fi

# Builds (incrementally; the first device does the real work), installs and pushes
# games on one device.
install_on() {
    local UDID="$1"

    if [ "$APP_STEP" = 1 ]; then
        echo "==> Building ($CONFIGURATION) for device $UDID"
        # Device registration adds a new iPad/iPhone to the signing profile.
        xcodebuild \
            -project "$PROJECT/RenPyPlayer.xcodeproj" \
            -scheme "RenPy Player" \
            -configuration "$CONFIGURATION" \
            -destination "id=$UDID" \
            -derivedDataPath "$DERIVED" \
            -allowProvisioningUpdates \
            -allowProvisioningDeviceRegistration \
            -quiet \
            build || return 1
    fi

    local APP
    APP="$(ls -d "$PRODUCTS/"*.app 2>/dev/null | head -n 1 || true)"
    if [ -z "$APP" ]; then
        echo "No build found in $PRODUCTS. Run ./install.sh without --games-only first." >&2
        return 1
    fi
    BUNDLE_ID="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$APP/Info.plist")"

    if [ "$APP_STEP" = 1 ]; then
        echo "==> Installing $(basename "$APP") ($BUNDLE_ID) on $UDID"
        xcrun devicectl device install app --device "$UDID" "$APP" || return 1
    fi

    if [ "$GAMES_STEP" = 1 ]; then
        DEVICE="$UDID" BUNDLE_ID="$BUNDLE_ID" "$ROOT/scripts/push_games.sh" || return 1
    fi
}

BUNDLE_ID=""
FAILED=""
DONE=""
for UDID in $UDIDS; do
    if install_on "$UDID"; then
        DONE="$DONE $UDID"
    else
        echo "==> Failed on device $UDID; continuing with the rest" >&2
        FAILED="$FAILED $UDID"
    fi
done

# Installing closed the app, so saves can be shared before it's opened again.
if [ "$SAVES_STEP" = 1 ] && [ -n "$DONE" ]; then
    # shellcheck disable=SC2086
    BUNDLE_ID="$BUNDLE_ID" python3 "$ROOT/scripts/sync_saves.py" $DONE || FAILED="$FAILED (saves)"
fi

if [ "$LAUNCH" = 1 ]; then
    for UDID in $DONE; do
        echo "==> Launching on $UDID"
        if ! xcrun devicectl device process launch --device "$UDID" --terminate-existing "$BUNDLE_ID" >/dev/null 2>&1; then
            echo "    Installed, but couldn't launch it (is the device locked?). Open it from the home screen."
        fi
    done
fi

if [ -n "$FAILED" ]; then
    echo "==> Failed on:$FAILED" >&2
    exit 1
fi
