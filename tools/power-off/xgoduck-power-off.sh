#!/bin/bash
# Host side of "Hey Ducky, shut down". Runs as root from xgoduck-power-off.service.
# The UNO Q starts again by itself after `poweroff` while it still has power, so
# this stops the App, makes the storage read-only and says when to use the switch.
set -u
request=$1
sound=$(dirname "$0")/switch-off-en.wav

# Deleting the request wakes the service once more; that run ends here.
[[ -f $request ]] || exit 0
fresh=$(find "$request" -maxdepth 0 -type f -mmin -1)
rm -f -- "$request"
[[ -n $fresh ]] || { echo 'Ignored an old request.'; exit 0; }

writable() { awk '$1 ~ "^/dev/" && $4 ~ /^rw(,|$)/ {print $2}' "${MOUNTS:-/proc/mounts}"; }

speak() {
    local card
    for card in /proc/asound/card[0-9]*; do
        [[ -f $card/usbid ]] || continue
        compgen -G "$card/pcm*p" >/dev/null || continue
        timeout 10 aplay -q -D "plughw:${card##*card},0" "$sound" && return
    done
    echo 'No USB speaker for the spoken signal.'
}

echo 'Closing the storage.'
systemctl stop arduino-app-cli.service docker.socket docker.service containerd.service xgoduck-ai-hardware.service
journalctl --relinquish-var  # Closes the log files; later messages stay in memory.
sync
echo s > "${SYSRQ:-/proc/sysrq-trigger}"
echo u > "${SYSRQ:-/proc/sysrq-trigger}"  # Remount every file system read-only.
for _ in {1..40}; do
    [[ -n $(writable) ]] || break
    sleep .5
done
if [[ -n $(writable) ]]; then
    echo "Still writable: $(writable | tr '\n' ' '). Restarting the board."
    systemctl --no-block reboot
    exit 1
fi
echo 'Storage is read-only. Safe to switch off.'
# Low-battery protection is stopped now, so keep reminding for a while.
for _ in {1..10}; do
    speak
    sleep "${REMIND_S:-60}"
done
