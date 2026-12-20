#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_PATH="${ORBIS_APP_PATH:-$HOME/Applications/Orbis.app}"
SRC_FILE="$ROOT_DIR/mac-agent/launcher/orbis_launcher.c"
BRIDGE_SCRIPT="$ROOT_DIR/mac-agent/orbis_bridge.py"
PYTHON_BIN="$(command -v python3)"
PYTHON_CFG="$(command -v python3-config || true)"

if [[ -z "$PYTHON_CFG" ]]; then
  PY_DIR="$(dirname "$PYTHON_BIN")"
  if [[ -x "$PY_DIR/python3-config" ]]; then
    PYTHON_CFG="$PY_DIR/python3-config"
  else
    echo "Error: python3-config not found. Install Python development headers." >&2
    exit 1
  fi
fi

if [[ ! -f "$SRC_FILE" ]]; then
  echo "Error: missing launcher source $SRC_FILE" >&2
  exit 1
fi

CONTENTS_DIR="$APP_PATH/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"
BIN_PATH="$MACOS_DIR/Orbis"

rm -rf "$APP_PATH"
mkdir -p "$MACOS_DIR" "$RESOURCES_DIR"

INCLUDES="$("$PYTHON_CFG" --includes)"
LDFLAGS="$("$PYTHON_CFG" --ldflags --embed)"

PY_RPATHS=()
while IFS= read -r rp; do
  [[ -n "$rp" ]] && PY_RPATHS+=("-Wl,-rpath,$rp")
done < <("$PYTHON_BIN" - <<'PY'
import os, sysconfig
seen = set()
for key in ("LIBDIR", "PYTHONFRAMEWORKPREFIX"):
    val = sysconfig.get_config_var(key)
    if val and os.path.isdir(val) and val not in seen:
        seen.add(val)
        print(val)
ver = f"{sysconfig.get_config_var('py_version_short') or ''}"
fw = sysconfig.get_config_var("PYTHONFRAMEWORKPREFIX")
if fw and ver:
    cand = os.path.join(fw, "Python.framework", "Versions", ver)
    if os.path.isdir(cand) and cand not in seen:
        print(cand)
PY
)

# shellcheck disable=SC2086
clang -O2 -Wall -Wextra \
  $INCLUDES \
  "$SRC_FILE" \
  $LDFLAGS \
  ${PY_RPATHS[@]+"${PY_RPATHS[@]}"} \
  -o "$BIN_PATH"

echo "Linked libraries for $BIN_PATH:"
otool -L "$BIN_PATH"

printf '%s\n' "$BRIDGE_SCRIPT" > "$RESOURCES_DIR/bridge_path.txt"

ICONSET_TMP="$(mktemp -d)"
trap 'rm -rf "$ICONSET_TMP"' EXIT
ICONSET_DIR="$ICONSET_TMP/Orbis.iconset"
mkdir -p "$ICONSET_DIR"

if "$PYTHON_BIN" - "$ICONSET_DIR" <<'PY'
import math, os, struct, sys, zlib

out_dir = sys.argv[1]

def write_png(path, size):
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    outer = size * 0.36
    inner = size * 0.25
    dot_r = size * 0.055
    bg = (10, 10, 10, 255)
    amber = (229, 166, 87, 255)
    corner_r = size * 0.22
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            # Rounded square mask
            dx_box = max(abs(x - cx) - (cx - corner_r), 0.0)
            dy_box = max(abs(y - cy) - (cy - corner_r), 0.0)
            if dx_box * dx_box + dy_box * dy_box > corner_r * corner_r:
                rows.extend((0, 0, 0, 0))
                continue
            d = math.hypot(x - cx, y - cy)
            if inner <= d <= outer or d <= dot_r:
                rows.extend(amber)
            else:
                rows.extend(bg)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), 9)
    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n")
        fh.write(chunk(b"IHDR", ihdr))
        fh.write(chunk(b"IDAT", idat))
        fh.write(chunk(b"IEND", b""))

for px, name in [
    (16, "icon_16x16.png"),
    (32, "icon_16x16@2x.png"),
    (32, "icon_32x32.png"),
    (64, "icon_32x32@2x.png"),
    (128, "icon_128x128.png"),
    (256, "icon_128x128@2x.png"),
    (256, "icon_256x256.png"),
    (512, "icon_256x256@2x.png"),
]:
    write_png(os.path.join(out_dir, name), px)
PY
then
  iconutil -c icns "$ICONSET_DIR" -o "$RESOURCES_DIR/Orbis.icns" >/dev/null 2>&1 || true
fi

cat > "$CONTENTS_DIR/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key>
  <string>dev.orbis.bridge</string>
  <key>CFBundleName</key>
  <string>Orbis</string>
  <key>CFBundleDisplayName</key>
  <string>Orbis</string>
  <key>CFBundleExecutable</key>
  <string>Orbis</string>
  <key>CFBundleIconFile</key>
  <string>Orbis</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>0.8.0</string>
  <key>CFBundleVersion</key>
  <string>8</string>
  <key>LSUIElement</key>
  <true/>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
  <key>NSLocalNetworkUsageDescription</key>
  <string>Orbis connects to your paired Android deck device over your local Wi-Fi network.</string>
</dict>
</plist>
EOF

codesign --force --deep --sign - --identifier dev.orbis.bridge "$APP_PATH"

"$BIN_PATH" "$BRIDGE_SCRIPT" --help >/dev/null
echo "Built, signed, and smoke-tested native macOS app bundle: $APP_PATH"
