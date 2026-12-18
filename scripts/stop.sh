#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PID_FILE="$ROOT_DIR/.orbis.pid"
PORT="${ORBIS_PORT:-8765}"

if [[ -f "$PID_FILE" ]]; then
  PID="$(cat "$PID_FILE")"
  if kill -0 "$PID" 2>/dev/null; then
    kill "$PID" 2>/dev/null || true
    for _ in 1 2 3 4 5; do
      kill -0 "$PID" 2>/dev/null || break
      sleep 0.3
    done
    kill -9 "$PID" 2>/dev/null || true
    echo "Stopped Orbis bridge (PID $PID)."
  else
    echo "Removed stale PID file (process $PID not running)."
  fi
  rm -f "$PID_FILE"
else
  echo "Orbis bridge is not running via .orbis.pid."
fi

ADB_BIN="adb"
if command -v adb >/dev/null 2>&1; then
  ADB_BIN="$(command -v adb)"
elif [[ -x "/opt/homebrew/bin/adb" ]]; then
  ADB_BIN="/opt/homebrew/bin/adb"
elif [[ -x "/Applications/IriunWebcam.app/Contents/MacOS/adb" ]]; then
  ADB_BIN="/Applications/IriunWebcam.app/Contents/MacOS/adb"
fi

if command -v "$ADB_BIN" >/dev/null 2>&1 || [[ -x "$ADB_BIN" ]]; then
  while IFS= read -r SER; do
    [[ -n "$SER" ]] || continue
    "$ADB_BIN" -s "$SER" reverse --remove "tcp:${PORT}" >/dev/null 2>&1 || true
    echo "Cleared USB adb reverse [$SER] for tcp:${PORT}."
  done <<< "$("$ADB_BIN" devices 2>/dev/null | awk 'NR>1 && $2=="device" {print $1}')"
fi
