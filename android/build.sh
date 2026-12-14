#!/usr/bin/env bash
# Build the native Android remote for Vega.
# Requirements: JDK 17+, Android SDK platform 35 / build-tools 36.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SDK="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-${LOCALAPPDATA:+$LOCALAPPDATA/Android/Sdk}}}"
if [[ ! -d "$SDK" ]]; then
  SDK="$HOME/Android/Sdk"
fi
BT="$(find "$SDK/build-tools" -maxdepth 1 -mindepth 1 -type d | sort -V | tail -1)"
PLATFORM="$SDK/platforms/android-35"
if [[ ! -d "$PLATFORM" ]]; then
  PLATFORM="$(find "$SDK/platforms" -maxdepth 1 -mindepth 1 -type d | sort -V | tail -1)"
fi
ANDROID_JAR="$PLATFORM/android.jar"
JAVAC="${JAVAC:-javac}"
JAVA="${JAVA:-java}"

DIST="$ROOT/../dist"
mkdir -p "$ROOT/build" "$DIST"
OUT="$(mktemp -d "$ROOT/build/apk.XXXXXXXX")"
mkdir -p "$OUT/classes" "$OUT/dex"

"$BT/aapt2" compile --dir "$ROOT/res" -o "$OUT/compiled.zip"
"$BT/aapt2" link \
  -o "$OUT/unsigned.apk" \
  -I "$ANDROID_JAR" \
  --manifest "$ROOT/AndroidManifest.xml" \
  -R "$OUT/compiled.zip" \
  -A "$ROOT/../frontend/fonts" \
  --auto-add-overlay

mapfile -d '' -t sources < <(find "$ROOT/src" -name '*.java' -print0)
"$JAVAC" --release 11 -encoding UTF-8 \
  -classpath "$ANDROID_JAR" \
  -d "$OUT/classes" \
  "${sources[@]}"

mapfile -d '' -t classes < <(find "$OUT/classes" -name '*.class' -print0)
"$JAVA" -cp "$BT/lib/d8.jar" com.android.tools.r8.D8 \
  --lib "$ANDROID_JAR" \
  --min-api 23 \
  --output "$OUT/dex" \
  "${classes[@]}"

"${PYTHON:-python}" - "$OUT/unsigned.apk" "$OUT/dex/classes.dex" <<'PY'
import sys, zipfile
apk, dex = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(apk, 'a', compression=zipfile.ZIP_DEFLATED) as z:
    z.write(dex, 'classes.dex')
PY

"$BT/zipalign" -f 4 "$OUT/unsigned.apk" "$OUT/aligned.apk"

KEYSTORE="${VEGA_ANDROID_KEYSTORE:-$ROOT/vega-release.jks}"
KEY_ALIAS="${VEGA_ANDROID_KEY_ALIAS:-vega}"
if [[ -z "${VEGA_ANDROID_STORE_PASSWORD:-}" ]]; then
  if [[ ! -t 0 ]]; then
    printf '%s\n' 'Set VEGA_ANDROID_STORE_PASSWORD for non-interactive APK signing.' >&2
    exit 1
  fi
  read -rsp 'Android keystore password: ' VEGA_ANDROID_STORE_PASSWORD
  printf '\n' >&2
fi
export VEGA_ANDROID_STORE_PASSWORD
export VEGA_ANDROID_KEY_PASSWORD="${VEGA_ANDROID_KEY_PASSWORD:-$VEGA_ANDROID_STORE_PASSWORD}"

if [[ ! -f "$KEYSTORE" ]]; then
  keytool -genkeypair \
    -keystore "$KEYSTORE" -storetype JKS -storepass:env VEGA_ANDROID_STORE_PASSWORD \
    -keypass:env VEGA_ANDROID_KEY_PASSWORD \
    -alias "$KEY_ALIAS" -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=Vega-109,O=Home,C=RU"
fi

"$JAVA" -jar "$BT/lib/apksigner.jar" sign \
  --ks "$KEYSTORE" --ks-pass env:VEGA_ANDROID_STORE_PASSWORD \
  --key-pass env:VEGA_ANDROID_KEY_PASSWORD --ks-key-alias "$KEY_ALIAS" \
  --min-sdk-version 23 \
  --out "$OUT/signed.apk" \
  "$OUT/aligned.apk"
unset VEGA_ANDROID_STORE_PASSWORD VEGA_ANDROID_KEY_PASSWORD

"$JAVA" -jar "$BT/lib/apksigner.jar" verify "$OUT/signed.apk"
"$BT/zipalign" -c 4 "$OUT/signed.apk"
mv -f -- "$OUT/signed.apk" "$DIST/vega-109-android.apk"
echo "APK: $DIST/vega-109-android.apk"
