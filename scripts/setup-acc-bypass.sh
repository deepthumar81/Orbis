#!/usr/bin/env bash
# Optional helper for rooted Android devices with ACC installed.
# Configures true hardware idle/bypass mode on MediaTek devices exposing
# /proc/mtk_battery_cmd/current_cmd (e.g., Moto G31 / Helio G85).
set -euo pipefail

PAUSE_CAP="${1:-60}"
RESUME_CAP="${2:-45}"
MAX_TEMP="${3:-42}"
RESUME_TEMP="${4:-38}"

if ! command -v adb >/dev/null 2>&1; then
  echo "Error: adb not found in PATH." >&2
  exit 1
fi

ACC_BIN="$(adb shell 'su -c "command -v acc || (test -x /dev/acc && echo /dev/acc) || (test -x /data/adb/vr25/acc/acc.sh && echo /data/adb/vr25/acc/acc.sh)"' | tr -d '\r')"
if [[ -z "$ACC_BIN" ]]; then
  echo "Error: ACC is not installed on the connected rooted device." >&2
  echo "Install official VR-25 ACC via Magisk first, then re-run this script." >&2
  exit 1
fi

HAS_MTK="$(adb shell 'su -c "test -w /proc/mtk_battery_cmd/current_cmd && echo yes || echo no"' | tr -d '\r')"
if [[ "$HAS_MTK" != "yes" ]]; then
  echo "Warning: /proc/mtk_battery_cmd/current_cmd not found on this device." >&2
  echo "Run '$ACC_BIN -t' on your device to auto-detect the best charging switch." >&2
  exit 1
fi

echo "Configuring ACC ($ACC_BIN): pause=${PAUSE_CAP}% resume=${RESUME_CAP}% temp=${RESUME_TEMP}-${MAX_TEMP}C..."
adb shell "su -c '$ACC_BIN -s discharge_polarity=- s=\"/proc/mtk_battery_cmd/current_cmd 0::0 0::1 --\" pbim=true pc=${PAUSE_CAP} rc=${RESUME_CAP} sc=5 mt=${MAX_TEMP} rt=${RESUME_TEMP} && $ACC_BIN -D restart'"

sleep 4
echo "Live verification:"
adb shell 'su -c "echo current_cmd:\$(cat /proc/mtk_battery_cmd/current_cmd); echo capacity:\$(cat /sys/class/power_supply/battery/capacity)%; echo status:\$(cat /sys/class/power_supply/battery/status); echo current_now:\$(cat /sys/class/power_supply/battery/current_now)"'
