#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLIST_PATH="$HOME/Library/LaunchAgents/com.orbis.bridge.plist"
APP_PATH="${ORBIS_APP_PATH:-$HOME/Applications/Orbis.app}"
USER_UID="$(id -u)"

if [[ -f "$PLIST_PATH" ]]; then
  launchctl bootout "gui/${USER_UID}/com.orbis.bridge" 2>/dev/null || launchctl unload "$PLIST_PATH" 2>/dev/null || true
  rm -f "$PLIST_PATH"
  echo "Unloaded and removed LaunchAgent: $PLIST_PATH"
fi

if [[ -d "$APP_PATH" ]]; then
  rm -rf "$APP_PATH"
  echo "Removed app bundle: $APP_PATH"
fi

"$ROOT_DIR/scripts/stop.sh" || true
rm -f "$ROOT_DIR/orbis.log" "$ROOT_DIR/.orbis.pid"
echo "Orbis cleanly stopped and removed from macOS startup. (Repo files left intact.)"
