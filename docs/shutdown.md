# Switch Duck off safely by voice

Cutting the power while Duck runs can damage its log files. `sudo poweroff` avoids
that, but the UNO Q starts again by itself a few seconds later while the battery is
still on. “Hey Ducky, shut down” makes Duck safe to switch off, with no hurry.

Tried once on a real Duck: it was ready to switch off about 30 seconds after the request.
The last sentence is a recording and sounds quieter than the chat voice.

## What happens

1. Say “Hey Ducky, shut down.” Duck asks whether it should.
2. Say yes. Duck sits down, releases its motors and says goodbye.
3. **Wait** until it says “I am ready. You can switch me off now.”
4. Use the power switch. There is no hurry: Duck repeats the sentence every minute, up to 10 times.

If Duck says “Wait thirty seconds. Then switch me off.” instead, do exactly that. It could
not lock the storage directly and is closing it another way, after which it cannot speak.

“Stop” cancels it until Duck has said goodbye. If you hear an alarm sound instead, Duck is still
running normally; ask “why didn't you shut down?” If it cannot sit, for example because it is
lying down, hold it, say “release the motors” and ask again.

After step 3 Duck does not listen any more. The board is still on and uses the
battery, and the App's low-battery protection is off, so do use the switch. To wake
Duck up, switch it off and on again.

If you hear nothing within two minutes, the speaker may be
unplugged. Run `ssh -t arduino@<board-ip> "sudo poweroff"` and use the switch about
8 seconds after the connection closes. The board starts again about 4 seconds later.

## Install

For app 0.3.11. Lay Duck down or hold it, with its motors released. First run
`install-marker-navigation.sh` as described in [marker-navigation.md](marker-navigation.md).
Run it again if you installed an earlier version. Then, once:

```sh
bash xgoduck_runtime_arduino-master/tools/install-power-off.sh
```

It asks for the board's password, because closing the storage needs administrator
rights. It adds one small service and no network access. `--undo` removes it.

## How it works

The App runs in a container and cannot shut the board down. It writes
`data/power-off/request`, and the service `xgoduck-power-off` reacts to it. The
service stops the App and Docker, closes the logs, makes every disk read-only, checks that, and
then plays the sentence. If a disk stays writable, it
says to wait 30 seconds and runs `halt`, which did not start the board again when tried once on a duck.
Its log is only in memory (`journalctl -u xgoduck-power-off`) and is gone after the switch.

The recorded sentences were made with SVOX Pico (`pico2wave -l en-US`).
