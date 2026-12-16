#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PID_FILE="$ROOT_DIR/.orbis.pid"
LOG_FILE="$ROOT_DIR/orbis.log"
PORT="${ORBIS_PORT:-8765}"
DAEMON=false
OPEN_ON_PHONE=false
EXTRA_ARGS=()

for arg in "$@"; do
  case "$arg" in
    --daemon) DAEMON=true ;;
    --open) OPEN_ON_PHONE=true ;;
    --no-sleep-sync|--verbose) EXTRA_ARGS+=("$arg") ;;
    *)
      echo "Usage: $0 [--daemon] [--open] [--no-sleep-sync] [--verbose]" >&2
      exit 1
      ;;
  esac
done

if [[ -f "$PID_FILE" ]] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
  echo "Orbis bridge is already running (PID $(cat "$PID_FILE")). Run ./scripts/stop.sh first."
  exit 0
fi

if command -v adb >/dev/null 2>&1; then
  if adb devices | grep -q $'\tdevice$'; then
    adb reverse "tcp:${PORT}" "tcp:${PORT}" >/dev/null 2>&1 && \
      echo "USB adb reverse enabled: phone 127.0.0.1:${PORT} -> Mac 127.0.0.1:${PORT}" || true
  else
    echo "Note: No authorized Android device detected yet; Orbis will auto-enable adb reverse once plugged in."
  fi
else
  echo "Warning: adb not found in PATH. Install via: brew install --cask android-platform-tools"
fi

open_phone_ui() {
  if command -v adb >/dev/null 2>&1 && adb devices | grep -q $'\tdevice$'; then
    if adb shell pm path dev.orbis.companion >/dev/null 2>&1; then
      adb shell am start -n dev.orbis.companion/.MainActivity >/dev/null 2>&1 || true
      echo "Launched native Orbis app (dev.orbis.companion) on connected Android device."
    else
      adb shell am start -a android.intent.action.VIEW -d "http://127.0.0.1:${PORT}" >/dev/null 2>&1 || true
      echo "Opened http://127.0.0.1:${PORT} in Android browser (install android-app/dist/Orbis.apk for native fullscreen)."
    fi
  fi
}

if $DAEMON; then
  nohup python3 "$ROOT_DIR/mac-agent/orbis_bridge.py" --port "$PORT" ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"} >"$LOG_FILE" 2>&1 &
  echo $! > "$PID_FILE"
  sleep 1
  if kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    echo "Orbis bridge started in background (PID $(cat "$PID_FILE"), log: $LOG_FILE)."
    $OPEN_ON_PHONE && open_phone_ui
  else
    echo "Failed to start Orbis bridge. Check $LOG_FILE." >&2
    rm -f "$PID_FILE"
    exit 1
  fi
else
  if $OPEN_ON_PHONE; then
    (sleep 1.5 && open_phone_ui) &
  fi
  exec python3 "$ROOT_DIR/mac-agent/orbis_bridge.py" --port "$PORT" ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"}
fi
