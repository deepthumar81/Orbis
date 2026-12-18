#!/usr/bin/env bash
set -euo pipefail

SERIAL=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -s)
      SERIAL="${2:-}"
      shift 2
      ;;
    *)
      echo "Usage: $0 [-s <adb-serial>]" >&2
      exit 1
      ;;
  esac
done

ADB_BIN="adb"
if command -v adb >/dev/null 2>&1; then
  ADB_BIN="$(command -v adb)"
elif [[ -x "/opt/homebrew/bin/adb" ]]; then
  ADB_BIN="/opt/homebrew/bin/adb"
elif [[ -x "/Applications/IriunWebcam.app/Contents/MacOS/adb" ]]; then
  ADB_BIN="/Applications/IriunWebcam.app/Contents/MacOS/adb"
fi

adb_cmd() {
  if [[ -n "$SERIAL" ]]; then
    "$ADB_BIN" -s "$SERIAL" "$@"
  else
    "$ADB_BIN" "$@"
  fi
}

STATE="$(adb_cmd get-state 2>/dev/null || true)"
if [[ "$STATE" != "device" ]]; then
  echo "Error: Target Android device not ready via ADB (state='$STATE')." >&2
  exit 1
fi

if ! adb_cmd shell "su -c 'id -u'" 2>/dev/null | grep -qx "0"; then
  echo "Error: Root (su) access is required to install /data/adb/service.d/orbis-adb-guard.sh." >&2
  exit 1
fi

adb_cmd shell "su -c 'mkdir -p /data/adb/service.d'"

cat <<'EOF' | adb_cmd shell "su -c 'cat > /data/adb/service.d/orbis-adb-guard.sh && chown 0:0 /data/adb/service.d/orbis-adb-guard.sh && chmod 0755 /data/adb/service.d/orbis-adb-guard.sh && sh -n /data/adb/service.d/orbis-adb-guard.sh'"
#!/system/bin/sh
# Orbis boot safeguard: ensures ADB is always restored after reboot
i=0
while [ "$(getprop sys.boot_completed)" != "1" ] && [ "$i" -lt 60 ]; do
  sleep 1
  i=$((i + 1))
done
sleep 2
rm -f /data/local/tmp/orbis_aoa_handoff.pid
setprop persist.sys.usb.config adb
settings put global adb_enabled 1
EOF

echo "Installed and verified /data/adb/service.d/orbis-adb-guard.sh on device."
adb_cmd shell "su -c 'ls -l /data/adb/service.d/orbis-adb-guard.sh'"
