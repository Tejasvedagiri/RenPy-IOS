#!/bin/bash
# Prints the hardware UDID of a connected iPhone or iPad (used by both xcodebuild and devicectl).
#
#   scripts/device_udid.sh [name-or-udid]   # default: the first paired physical device
#   scripts/device_udid.sh --all            # every paired, reachable device, one per line

set -euo pipefail

DEVICES_JSON="$(mktemp)"
trap 'rm -f "$DEVICES_JSON"' EXIT
xcrun devicectl list devices --quiet --json-output "$DEVICES_JSON" >/dev/null
UDID="$(python3 - "$DEVICES_JSON" "${1:-}" <<'EOF'
import json, sys
devices = json.load(open(sys.argv[1]))["result"]["devices"]
want = sys.argv[2]
all_devices = want == "--all"
for d in devices:
    hw, props = d.get("hardwareProperties", {}), d.get("deviceProperties", {})
    conn = d.get("connectionProperties", {})
    if hw.get("reality") != "physical" or hw.get("platform") != "iOS":
        continue
    ids = {hw.get("udid"), d.get("identifier"), props.get("name")}
    if want and not all_devices and want not in ids:
        continue
    if not want or all_devices:
        if conn.get("pairingState") != "paired":
            continue
        # Paired devices that are off or out of range have no transport.
        if all_devices and not conn.get("transportType"):
            continue
    print(hw["udid"])
    if not all_devices:
        break
EOF
)"
if [ -z "$UDID" ]; then
    MATCH="${1:-}"
    [ "$MATCH" = "--all" ] && MATCH=""
    echo "No connected iPhone or iPad found${MATCH:+ matching '$MATCH'}. Plug it in, unlock it and trust this Mac." >&2
    exit 1
fi
echo "$UDID"
