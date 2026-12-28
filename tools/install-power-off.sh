#!/usr/bin/env bash
# Set up the host side of "Hey Ducky, shut down", or remove it with --undo. Asks for the board's password.
# Install the voice command itself with install-marker-navigation.sh.
set -euo pipefail
(( EUID == 0 )) || exec sudo bash "$0" "$@"

SOURCE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/power-off
APP=/var/lib/arduino-app-cli/releases/xgoduck-ai-0-3-10-unoq
UNDO=false
for argument in "$@"; do
    case $argument in
        --undo) UNDO=true ;;
        /*) APP=${argument%/} ;;
        *) echo "Usage: $0 [--undo] [/path/to/installed/app]" >&2; exit 2 ;;
    esac
done
LIBRARY=${LIBRARY:-/usr/local/lib/xgoduck-power-off}
UNITS=${UNITS:-/etc/systemd/system}
FOLDER=$APP/data/power-off

if $UNDO; then
    systemctl disable --now xgoduck-power-off.path || true
    rm -rf "$LIBRARY" "$UNITS"/xgoduck-power-off.{path,service} "$FOLDER"
    systemctl daemon-reload
    echo 'Removed.'
    exit 0
fi

[[ -d $APP/data ]] || { echo "No Duck app found in $APP. Pass its path as an argument." >&2; exit 1; }
[[ $APP =~ ^[A-Za-z0-9/._-]+$ ]] || { echo 'The app path has unsupported characters.' >&2; exit 1; }

install -d -m 0755 "$LIBRARY"
install -m 0755 "$SOURCE/xgoduck-power-off.sh" "$LIBRARY/"
install -m 0644 "$SOURCE/switch-off-en.wav" "$LIBRARY/"
# PathChanged ignores a file that already exists, so an old request cannot act at startup.
cat > "$UNITS/xgoduck-power-off.path" <<UNIT
[Unit]
Description=Watch for the XGO Duck voice shutdown request

[Path]
PathChanged=$FOLDER/request

[Install]
WantedBy=multi-user.target
UNIT
cat > "$UNITS/xgoduck-power-off.service" <<UNIT
[Unit]
Description=Stop XGO Duck and make its storage safe to switch off

[Service]
Type=oneshot
ExecStart=$LIBRARY/xgoduck-power-off.sh $FOLDER/request
UNIT
systemctl daemon-reload
# The App offers the voice command only when this folder exists, so it comes last.
rm -f "$FOLDER/request"
systemctl enable --now xgoduck-power-off.path
install -d -m 0755 -o arduino -g arduino "$FOLDER"
systemctl restart xgoduck-power-off.path
echo 'Ready. Say: Hey Ducky, shut down.'
