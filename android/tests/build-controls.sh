#!/usr/bin/env bash
# Build the isolated UI test APK with a disposable signing key.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mkdir -p "$root/build"
stage="$(mktemp -d "$root/build/controls.XXXXXXXX")"
mkdir -p "$stage/android" "$stage/frontend"
cp -R "$root/src" "$root/res" "$root/build.sh" "$stage/android/"
cp "$root/tests/ControlsTest.java" "$stage/android/src/eu/vega109/app/"
cp -R "$root/../frontend/fonts" "$stage/frontend/"
"${PYTHON:-python}" - "$root/AndroidManifest.xml" "$stage/android/AndroidManifest.xml" <<'PY'
from pathlib import Path
import sys
import secrets
manifest=Path(sys.argv[1]).read_text(encoding="utf-8")
package="eu.vega109.tests.p"+secrets.token_hex(4)
print("Test component",package+"/eu.vega109.app.ControlsTest")
manifest=manifest.replace('package="eu.vega109.app"', 'package="'+package+'"')
manifest=manifest.replace('android:name=".MainActivity"', 'android:name="eu.vega109.app.MainActivity"')
manifest=manifest.replace('</application>', '<activity android:name="eu.vega109.app.ControlsTest" android:exported="true" /></application>')
Path(sys.argv[2]).write_text(manifest,encoding="utf-8")
PY
export VEGA_ANDROID_KEYSTORE="$stage/test.jks"
VEGA_ANDROID_STORE_PASSWORD="$("${PYTHON:-python}" -c 'import secrets; print(secrets.token_hex(24))')"
export VEGA_ANDROID_STORE_PASSWORD
unset VEGA_ANDROID_KEY_PASSWORD
bash "$stage/android/build.sh"
