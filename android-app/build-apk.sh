#!/usr/bin/env bash
# Zero-Gradle reproducible APK builder using official Android SDK CLI tools
# (aapt2 + javac + d8 + zipalign + apksigner). Bundles ui/ into assets/ui/
# so Moto G31 runs 100% standalone offline when Mac is turned off.
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$APP_DIR/.." && pwd)"
BUILD_DIR="$APP_DIR/build"
DIST_DIR="$APP_DIR/dist"
KEYSTORE_DIR="$APP_DIR/.keystore"
KEYSTORE="$KEYSTORE_DIR/debug.keystore"
INSTALL=false

for arg in "$@"; do
  case "$arg" in
    --install) INSTALL=true ;;
    *) echo "Usage: $0 [--install]" >&2; exit 1 ;;
  esac
done

# Locate Java 17+
if [[ -z "${JAVA_HOME:-}" ]]; then
  if [[ -d "/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home" ]]; then
    export JAVA_HOME="/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home"
  elif [[ -d "/usr/local/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home" ]]; then
    export JAVA_HOME="/usr/local/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home"
  fi
fi
export PATH="${JAVA_HOME:-}/bin:$PATH"

# Locate Android SDK
SDK_ROOT="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-/opt/homebrew/share/android-commandlinetools}}"
ANDROID_JAR="$(ls -d "$SDK_ROOT"/platforms/android-*/android.jar 2>/dev/null | sort -V | tail -n 1 || true)"
BT_DIR="$(ls -d "$SDK_ROOT"/build-tools/* 2>/dev/null | sort -V | tail -n 1 || true)"

if [[ -z "$ANDROID_JAR" || -z "$BT_DIR" ]]; then
  echo "Error: Android SDK platform or build-tools missing under $SDK_ROOT" >&2
  echo "Run: sdkmanager 'platforms;android-34' 'build-tools;34.0.0'" >&2
  exit 1
fi

echo "Using JAVA_HOME: ${JAVA_HOME:-system}"
echo "Using platform:  $ANDROID_JAR"
echo "Using build-tools: $BT_DIR"

rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR/res_compiled" "$BUILD_DIR/assets/ui" "$BUILD_DIR/gen" "$BUILD_DIR/classes" "$BUILD_DIR/dex" "$DIST_DIR" "$KEYSTORE_DIR"

# 0. Stage single-source-of-truth UI assets into APK assets/ui/
cp "$ROOT_DIR/ui/index.html" "$ROOT_DIR/ui/style.css" "$ROOT_DIR/ui/app.js" "$ROOT_DIR/ui/burnin.js" "$BUILD_DIR/assets/ui/"

# 1. Compile XML resources
"$BT_DIR/aapt2" compile --dir "$APP_DIR/res" -o "$BUILD_DIR/res_compiled/resources.zip"

# 2. Link manifest + resources + bundled offline UI assets and generate R.java
"$BT_DIR/aapt2" link \
  -I "$ANDROID_JAR" \
  --manifest "$APP_DIR/AndroidManifest.xml" \
  -A "$BUILD_DIR/assets" \
  --java "$BUILD_DIR/gen" \
  -o "$BUILD_DIR/unaligned.apk" \
  "$BUILD_DIR/res_compiled/resources.zip"

# 3. Compile Java sources (targeting Java 8 bytecode for Android 8.0+ compatibility)
javac --release 8 \
  -cp "$ANDROID_JAR" \
  -d "$BUILD_DIR/classes" \
  "$BUILD_DIR/gen/dev/orbis/companion/R.java" \
  "$APP_DIR/src/dev/orbis/companion/MorningWakeReceiver.java" \
  "$APP_DIR/src/dev/orbis/companion/MainActivity.java"

# 4. Convert .class -> classes.dex
CLASS_FILES=()
while IFS= read -r -d '' f; do
  CLASS_FILES+=("$f")
done < <(find "$BUILD_DIR/classes" -name '*.class' -print0)

"$BT_DIR/d8" \
  --min-api 26 \
  --lib "$ANDROID_JAR" \
  --output "$BUILD_DIR/dex" \
  "${CLASS_FILES[@]}"

# 5. Package classes.dex into APK
(cd "$BUILD_DIR/dex" && zip -q -u "$BUILD_DIR/unaligned.apk" classes.dex)

# 6. Align APK
"$BT_DIR/zipalign" -f -p 4 "$BUILD_DIR/unaligned.apk" "$BUILD_DIR/aligned.apk"

# 7. Generate local signing key if missing & sign APK
if [[ ! -f "$KEYSTORE" ]]; then
  keytool -genkeypair -v \
    -keystore "$KEYSTORE" \
    -storepass orbisdebug \
    -keypass orbisdebug \
    -alias orbis \
    -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=Orbis,OU=Dev,O=Orbis,L=Local,ST=Local,C=US" >/dev/null 2>&1
fi

"$BT_DIR/apksigner" sign \
  --ks "$KEYSTORE" \
  --ks-pass pass:orbisdebug \
  --key-pass pass:orbisdebug \
  --ks-key-alias orbis \
  --out "$DIST_DIR/Orbis.apk" \
  "$BUILD_DIR/aligned.apk"

"$BT_DIR/apksigner" verify "$DIST_DIR/Orbis.apk"
ls -lh "$DIST_DIR/Orbis.apk"

if [[ "$INSTALL" == true ]]; then
  adb install -r "$DIST_DIR/Orbis.apk"
fi
