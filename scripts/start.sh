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

ADB_BIN="adb"
if command -v adb >/dev/null 2>&1; then
  ADB_BIN="$(command -v adb)"
elif [[ -x "/opt/homebrew/bin/adb" ]]; then
  ADB_BIN="/opt/homebrew/bin/adb"
elif [[ -x "/Applications/IriunWebcam.app/Contents/MacOS/adb" ]]; then
  ADB_BIN="/Applications/IriunWebcam.app/Contents/MacOS/adb"
fi

list_adb_serials() {
  "$ADB_BIN" devices 2>/dev/null | awk 'NR>1 && $2=="device" {print $1}'
}

if command -v "$ADB_BIN" >/dev/null 2>&1 || [[ -x "$ADB_BIN" ]]; then
  SERIALS="$(list_adb_serials)"
  if [[ -n "$SERIALS" ]]; then
    while IFS= read -r SER; do
      [[ -n "$SER" ]] || continue
      "$ADB_BIN" -s "$SER" reverse "tcp:${PORT}" "tcp:${PORT}" >/dev/null 2>&1 && \
        echo "USB adb reverse enabled [$SER]: phone 127.0.0.1:${PORT} -> Mac 127.0.0.1:${PORT}" || true
    done <<< "$SERIALS"
  else
    echo "Note: No authorized Android device detected yet; Orbis will auto-enable adb reverse once plugged in."
  fi
else
  echo "Warning: adb not found in PATH. Install via: brew install --cask android-platform-tools"
fi

open_phone_ui() {
  if command -v "$ADB_BIN" >/dev/null 2>&1 || [[ -x "$ADB_BIN" ]]; then
    local idx=0
    while IFS= read -r SER; do
      [[ -n "$SER" ]] || continue
      local mode="hud"
      if [[ $idx -ge 1 ]]; then
        mode="deck"
      fi
      if "$ADB_BIN" -s "$SER" shell pm path dev.orbis.companion >/dev/null 2>&1; then
        "$ADB_BIN" -s "$SER" shell am start -n dev.orbis.companion/.MainActivity --es mode "$mode" >/dev/null 2>&1 || true
        echo "Launched native Orbis app ($mode) on $SER."
      else
        local url="http://127.0.0.1:${PORT}"
        [[ "$mode" == "deck" ]] && url="${url}/?mode=deck"
        "$ADB_BIN" -s "$SER" shell am start -a android.intent.action.VIEW -d "$url" >/dev/null 2>&1 || true
        echo "Opened $url on $SER."
      fi
      idx=$((idx + 1))
    done <<< "$(list_adb_serials)"
  fi
}

if $DAEMON; then
  nohup python3 "$ROOT_DIR/mac-agent/orbis_bridge.py" --port "$PORT" ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"} >"$LOG_FILE" 2>&1 &
  echo $! > "$PID_FILE"
  sleep 1
  if kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    echo "Orbis bridge started in background (PID $(cat "$PID_FILE"), log: $LOG_FILE)."
    if $OPEN_ON_PHONE; then open_phone_ui; fi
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
