#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_PATH="${ORBIS_APP_PATH:-$HOME/Applications/Orbis.app}"
APP_BIN="$APP_PATH/Contents/MacOS/Orbis"
PLIST_DIR="$HOME/Library/LaunchAgents"
PLIST_PATH="$PLIST_DIR/com.orbis.bridge.plist"
ADB_DIR="$(dirname "$(command -v adb || echo /opt/homebrew/bin/adb)")"
USER_UID="$(id -u)"

"$ROOT_DIR/scripts/build-mac-app.sh"

mkdir -p "$PLIST_DIR"

# Stop any manually started background bridge so launchd owns ports 8765/8766 cleanly
if [[ -x "$ROOT_DIR/scripts/stop.sh" ]]; then
  "$ROOT_DIR/scripts/stop.sh" >/dev/null 2>&1 || true
fi

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.orbis.bridge</string>
  <key>ProgramArguments</key>
  <array>
    <string>${APP_BIN}</string>
    <string>${ROOT_DIR}/mac-agent/orbis_bridge.py</string>
  </array>
  <key>AssociatedBundleIdentifiers</key>
  <array>
    <string>dev.orbis.bridge</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${ROOT_DIR}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>${ADB_DIR}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>5</integer>
  <key>StandardOutPath</key>
  <string>${ROOT_DIR}/orbis.log</string>
  <key>StandardErrorPath</key>
  <string>${ROOT_DIR}/orbis.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/${USER_UID}/com.orbis.bridge" 2>/dev/null || launchctl unload "$PLIST_PATH" 2>/dev/null || true
sleep 0.5
launchctl bootstrap "gui/${USER_UID}" "$PLIST_PATH" 2>/dev/null || launchctl load "$PLIST_PATH"
launchctl kickstart -k "gui/${USER_UID}/com.orbis.bridge" 2>/dev/null || true

echo "Installed and started user LaunchAgent: $PLIST_PATH"
echo "To remove completely at any time, run: ./scripts/uninstall.sh"
