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

if command -v adb >/dev/null 2>&1 && adb devices | grep -q $'\tdevice$'; then
  adb reverse --remove "tcp:${PORT}" >/dev/null 2>&1 || true
  echo "Cleared USB adb reverse for tcp:${PORT}."
fi
