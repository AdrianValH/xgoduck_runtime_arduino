#!/usr/bin/env bash
# Add marker navigation, battery care and voice shutdown to an installed XGO Duck AI 0.3.11, or remove it with --undo.
# Run on the UNO Q as arduino, with Duck supported and its motors released.
set -euo pipefail

SOURCE=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
APP=/var/lib/arduino-app-cli/releases/xgoduck-ai-0-3-11-unoq
# 0.3.11 app files with the marker and battery calls merged in, and the hashes of the files they replace.
PORTED=$SOURCE/tools/marker-navigation-0.3.11
FILES=(duck_sound.py duck_thing.py motion_access.py voice_application.py voice_process.py)
ADDED=(marker_nav.py battery_care.py power_off.py assets/need-charge-en.wav assets/charge-me-en.wav)
WHEEL_URL=https://files.pythonhosted.org/packages/69/4e/116720df7f1f7f3b59abc608ca30fbec9d2b3ae810afe4e4d26483d9dfa0/opencv_python_headless-4.12.0.88-cp37-abi3-manylinux2014_aarch64.manylinux_2_17_aarch64.whl
WHEEL_SHA256=aeb4b13ecb8b4a0beb2668ea07928160ea7c2cd2d9b5ef571bbee6bafe9cc8d0

UNDO=false
for argument in "$@"; do
    case $argument in
        --undo) UNDO=true ;;
        /*) APP=${argument%/} ;;
        *) echo "Usage: $0 [--undo] [/path/to/installed/app]" >&2; exit 2 ;;
    esac
done
BACKUP=$APP/data/before-marker-navigation

[[ -f $APP/version.txt ]] || { echo "No Duck app found in $APP. Pass its path as an argument." >&2; exit 1; }
[[ $(<"$APP/version.txt") == 0.3.11 ]] || { echo "This add-on is for version 0.3.11 only. Nothing was changed." >&2; exit 1; }
SUDO=()
[[ -w $APP/python ]] || SUDO=(sudo)

if $UNDO; then
    [[ -d $BACKUP ]] || { echo "Marker navigation is not installed." >&2; exit 1; }
    arduino-app-cli app stop "$APP" || true
    for file in "${FILES[@]}"; do
        # An older version of this add-on changed fewer files.
        [[ ! -f $BACKUP/$file ]] || "${SUDO[@]}" cp -p "$BACKUP/$file" "$APP/python/$file"
    done
    for file in "${ADDED[@]}"; do "${SUDO[@]}" rm -f "$APP/python/$file"; done
    "${SUDO[@]}" rm -rf "$APP/python/vendor/opencv" "$BACKUP"
    arduino-app-cli app start --no-prepare "$APP"
    echo "Removed. The original files are back."
    exit 0
fi

# Never overwrite files that someone changed after installing 0.3.11.
for file in "${FILES[@]}"; do
    [[ ! -f $BACKUP/$file ]] || continue
    (cd "$APP/python" && grep "  $file\$" "$PORTED/base.sha256" | sha256sum --check --quiet) || {
        echo "$file is not the original 0.3.11 one. Nothing was changed." >&2; exit 1; }
done

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
if [[ ! -d $APP/python/vendor/opencv/cv2 ]]; then
    echo "Downloading OpenCV (33 MB)..."
    curl -fL --retry 3 -o "$WORK/opencv.whl" "$WHEEL_URL"
    echo "$WHEEL_SHA256  $WORK/opencv.whl" | sha256sum --check --quiet
    python3 -I -m zipfile -e "$WORK/opencv.whl" "$WORK/opencv"
fi

arduino-app-cli app stop "$APP" || true
"${SUDO[@]}" mkdir -p "$BACKUP"
for file in "${FILES[@]}"; do
    [[ ! -f $BACKUP/$file ]] || continue
    "${SUDO[@]}" cp -p "$APP/python/$file" "$BACKUP/$file.new"
    "${SUDO[@]}" mv "$BACKUP/$file.new" "$BACKUP/$file"
done
if [[ -d $WORK/opencv ]]; then
    "${SUDO[@]}" rm -rf "$APP/python/vendor/opencv"
    "${SUDO[@]}" cp -r "$WORK/opencv" "$APP/python/vendor/opencv"
fi
for file in "${ADDED[@]}"; do
    "${SUDO[@]}" install -m 0644 "$SOURCE/python/$file" "$APP/python/$file"
done
for file in "${FILES[@]}"; do
    "${SUDO[@]}" install -m 0644 "$PORTED/$file" "$APP/python/$file"
done
"${SUDO[@]}" chmod -R a+rX "$APP/python/vendor/opencv"
arduino-app-cli app start --no-prepare "$APP"
echo "Installed. Say: Hey Ducky, look for the marker."
