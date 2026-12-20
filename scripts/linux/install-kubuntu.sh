#!/usr/bin/env bash
set -euo pipefail

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "Error: install-kubuntu.sh is intended for Linux (Kubuntu/Ubuntu)." >&2
  exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PYTHON_BIN="$(command -v python3 || true)"
if [[ -z "$PYTHON_BIN" ]]; then
  echo "Error: python3 not found. Install python3 first." >&2
  exit 1
fi

MISSING_PKGS=()
command -v adb >/dev/null 2>&1 || MISSING_PKGS+=(android-tools-adb)
command -v ddcutil >/dev/null 2>&1 || MISSING_PKGS+=(ddcutil)

if [[ ${#MISSING_PKGS[@]} -gt 0 ]]; then
  echo "Installing required packages: ${MISSING_PKGS[*]}"
  sudo apt-get update
  sudo apt-get install -y "${MISSING_PKGS[@]}"
fi

if ! command -v playerctl >/dev/null 2>&1 && ! command -v qdbus6 >/dev/null 2>&1 && ! command -v qdbus >/dev/null 2>&1; then
  echo "Note: Neither playerctl nor qdbus6 found; install playerctl for Now Playing & media controls."
fi

# Configure non-root I2C permissions only if not already active (avoids unnecessary sudo prompts)
NEED_RELOGIN=false
HAS_I2C_GROUP=false
if id -nG "$USER" | grep -qw i2c; then
  HAS_I2C_GROUP=true
fi
HAS_READABLE_I2C=false
for dev in /dev/i2c-*; do
  if [[ -e "$dev" && -r "$dev" && -w "$dev" ]]; then
    HAS_READABLE_I2C=true
    break
  fi
done

if [[ "$HAS_I2C_GROUP" == "true" && "$HAS_READABLE_I2C" == "true" ]]; then
  echo "Non-root I2C permissions already active."
else
  if ! getent group i2c >/dev/null 2>&1; then
    sudo groupadd --system i2c
  fi
  if [[ "$HAS_I2C_GROUP" != "true" ]]; then
    sudo usermod -aG i2c "$USER"
    NEED_RELOGIN=true
  fi
  if getent group plugdev >/dev/null 2>&1 && ! id -nG "$USER" | grep -qw plugdev; then
    sudo usermod -aG plugdev "$USER"
    NEED_RELOGIN=true
  fi

  echo "i2c-dev" | sudo tee /etc/modules-load.d/orbis-i2c.conf >/dev/null
  sudo modprobe i2c-dev || true

  cat <<'EOF' | sudo tee /etc/udev/rules.d/45-orbis-i2c.rules >/dev/null
KERNEL=="i2c-[0-9]*", GROUP="i2c", MODE="0660"
EOF
  sudo udevadm control --reload-rules || true
  sudo udevadm trigger --subsystem-match=i2c-dev || true
fi

# Install user systemd service
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT_PATH="$UNIT_DIR/orbis-bridge.service"
mkdir -p "$UNIT_DIR"

cat > "$UNIT_PATH" <<EOF
[Unit]
Description=Orbis Companion Bridge (Kubuntu)
After=graphical-session.target network.target

[Service]
Type=simple
WorkingDirectory=${ROOT_DIR}
ExecStart=${PYTHON_BIN} ${ROOT_DIR}/mac-agent/orbis_bridge.py
Restart=always
RestartSec=5
StandardOutput=append:${ROOT_DIR}/orbis.log
StandardError=append:${ROOT_DIR}/orbis.log

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now orbis-bridge.service
sleep 1.5

echo ""
echo "=== Orbis Kubuntu Service Status ==="
systemctl --user is-active orbis-bridge.service || true
echo ""
echo "=== Connected ADB Devices ==="
adb devices || true
echo ""
echo "=== DDC/CI Monitor Check ==="
ddcutil detect --brief || echo "(No DDC monitor visible yet — verify permissions or HDMI/DP cable)"
echo ""
if [[ "$NEED_RELOGIN" == "true" ]]; then
  echo "NOTE: '$USER' was added to the i2c/plugdev group."
  echo "      Log out and log back in once so non-root DDC/CI permissions take effect."
fi
echo "Installed unit: $UNIT_PATH"
echo "To remove cleanly: ./scripts/linux/uninstall-kubuntu.sh"
