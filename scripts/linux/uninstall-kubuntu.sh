#!/usr/bin/env bash
set -euo pipefail

UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT_PATH="$UNIT_DIR/orbis-bridge.service"
PORT="${ORBIS_PORT:-8765}"

if command -v systemctl >/dev/null 2>&1; then
  systemctl --user disable --now orbis-bridge.service 2>/dev/null || true
  if [[ -f "$UNIT_PATH" ]]; then
    rm -f "$UNIT_PATH"
    echo "Removed systemd user unit: $UNIT_PATH"
  fi
  systemctl --user daemon-reload 2>/dev/null || true
fi

if command -v adb >/dev/null 2>&1; then
  while IFS= read -r SER; do
    [[ -n "$SER" ]] || continue
    adb -s "$SER" reverse --remove "tcp:${PORT}" >/dev/null 2>&1 || true
    echo "Cleared USB adb reverse [$SER] for tcp:${PORT}."
  done <<< "$(adb devices 2>/dev/null | awk 'NR>1 && $2=="device" {print $1}')"
fi

echo "Orbis Kubuntu service cleanly stopped and removed. (Repo files left intact.)"
