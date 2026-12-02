#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
addons="${LEGENDARYMIR_ADDONS:-$HOME/.local/share/LegendaryMir/game/etc/addons}"
[ -d "$addons" ] || { echo "No addons folder at $addons (set LEGENDARYMIR_ADDONS)"; exit 1; }
rm -rf "$addons/autohunt"
cp -r "$here/autohunt" "$addons/autohunt"
echo "autohunt copied to $addons/autohunt (type /reload in the game)"
