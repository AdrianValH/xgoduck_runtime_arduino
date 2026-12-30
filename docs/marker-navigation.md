# Walk to a printed marker

Duck can walk from where it stands (A) to a printed marker (B) in the same room.
It turns until the camera sees the marker, walks a short stretch, looks again, and
stops about 35 cm in front of it. Detection runs on the UNO Q. The voice command
itself still needs the internet.

On a real Duck, three walks from 1 m on carpet stopped at 35 cm, 2 to 4 cm beside the line.

## 1. Print the marker

Print [ducky-marker-0.pdf](ducky-marker-0.pdf) on A4 at **100% / actual size** and
check that the line under it measures 100 mm. Keep the white border and tape the
page completely flat (a curved or turned page moves the line Duck aims for), upright and at the height of Duck's camera.

## 2. Install

This add-on is for the full 0.3.11 installation. Lay Duck down or hold it, and
release its motors. On the UNO Q, over SSH as `arduino`:

```sh
curl -fL https://github.com/AdrianValH/xgoduck_runtime_arduino/archive/refs/heads/master.tar.gz | tar xz
bash xgoduck_runtime_arduino-master/tools/install-marker-navigation.sh
```

The installer checks that your app files are the original 0.3.11 ones, saves a copy,
downloads OpenCV and restarts the App. It does not touch the motor firmware,
calibration or account binding. Add `--undo` to go back.

## 3. Try it

1. Say “Hey Ducky, look for the marker.” Duck only reports the distance and direction.
2. Use a carpet or another floor with grip; on a smooth table Duck turns away while walking.
   A small swing to the side at every start is normal; Duck straightens itself while walking.
   Hold a hand near Duck, clear the floor, and stay away from stairs and table edges.
   With new or grippier soles, do the first walks with a hand right behind and in front of it.
3. Say “Hey Ducky, go to the marker.” Start about 1 m away.
4. Say “Hey Ducky, stop” to end it. The cockpit's Stop button works too.

Duck slows down before each stop and waits until it stands still before it looks around. If it
falls over, the walk ends there, also after it got up by itself; Duck does not continue or sit.

Close to the marker Duck checks in the picture how far beside the marker's middle line it stands. More
than 5 cm off, it takes up to three small steps sideways, and looks again after each one. This is new
and only tried in a simulation. Keep about 30 cm free on both sides, because Duck has no sensor there.

A happy sound means it arrived. A questioning sound means it did not; ask “what
happened with the marker?” to hear why.

For battery level, low-battery calls and walking to the charging station, see [battery.md](battery.md).

## If the distance is wrong

The camera's viewing angle is an estimate. Put the marker exactly 100 cm from the
camera and ask Duck to look for it. Then create `data/marker-navigation.json` in the
app folder with `focal_px` set to `554 × 100 / reported cm`, and restart the App:

```json
{"focal_px": 600}
```

`marker_mm` (black square size, default 150) and `stop_mm` (default 350) can be set
the same way. `tools/make-marker.py` makes markers 0 to 49; ask for one by number.

## Limits

- Duck does not walk around obstacles. If the distance sensor sees something closer
  than 20 cm before the marker, Duck stops. Without that sensor it has no obstacle check.
- Closer than about 50 cm the marker may not fit in the picture. Duck then looks up, down and a
  little to each side, and stops there. Hang the marker's centre level with the camera of a standing Duck.
- The marker must be visible from somewhere Duck can turn to. There is no map.
- In good light, expect a range of roughly 3 m.
