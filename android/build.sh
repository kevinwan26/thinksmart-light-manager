#!/bin/sh
set -eu
base=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
: "${ANDROID_HOME:?Set ANDROID_HOME to the Android SDK path}"
: "${JAVA_HOME:?Set JAVA_HOME to JDK 17 or newer}"
tools="$ANDROID_HOME/build-tools/35.0.0"
platform="$ANDROID_HOME/platforms/android-35/android.jar"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
out="$base/../dist/thinksmart-light-manager-0.2.0-android.apk"
mkdir -p "$work/res/drawable-nodpi" "$work/classes" "$work/dex" "$base/../dist"
cp -R "$base/res/xml" "$work/res/"
cp "$base/../app/logo.png" "$work/res/drawable-nodpi/logo.png"
"$tools/aapt2" compile --dir "$work/res" -o "$work/res.zip"
"$tools/aapt2" link -I "$platform" --manifest "$base/AndroidManifest.xml" -o "$work/unsigned.apk" "$work/res.zip"
"$JAVA_HOME/bin/javac" --release 8 -classpath "$platform" -d "$work/classes" "$base/src/MainActivity.java"
"$JAVA_HOME/bin/jar" cf "$work/classes.jar" -C "$work/classes" .
"$tools/d8" --lib "$platform" --min-api 28 --output "$work/dex" "$work/classes.jar"
(cd "$work/dex" && zip -q -g "$work/unsigned.apk" classes.dex)
"$tools/zipalign" -f 4 "$work/unsigned.apk" "$work/aligned.apk"
if [ "${ANDROID_SIGNING_KEYSTORE:-}" ]; then
    "$tools/apksigner" sign --ks "$ANDROID_SIGNING_KEYSTORE" --out "$out" "$work/aligned.apk"
else
    "$JAVA_HOME/bin/keytool" -genkeypair -keystore "$work/debug.p12" -storepass android -keypass android \
        -alias androiddebugkey -dname "CN=Android Debug,O=Android,C=US" -keyalg RSA -keysize 2048 -validity 365 >/dev/null
    "$tools/apksigner" sign --ks "$work/debug.p12" --ks-pass pass:android --out "$out" "$work/aligned.apk"
fi
"$tools/apksigner" verify --verbose "$out"
rm -f "$out.idsig"
