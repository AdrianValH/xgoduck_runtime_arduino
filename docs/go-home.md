# Go home when the battery is low

Duck can walk to a marker above its charging station and sit down in front of it.
**It does not charge by itself.** When it has sat down, turn the power switch off
and plug in the 8.4 V charger by hand. Keep the switch off while it charges.

This has been tested in simulation, not yet on a real Duck.

## 1. Set up

1. Get [walking to a marker](marker-navigation.md) working first, with marker 0.
2. If you installed marker walking before this page existed, run its installer again.
3. Print [ducky-marker-1.pdf](ducky-marker-1.pdf) at **100% / actual size**. This is
   the home marker. Tape it flat and upright at the height of Duck's camera.
4. Keep about 60 cm of clear floor in front of it. Duck stops about 35 cm away.

## 2. Try it by voice

Stand Duck on the floor about 1 m from the marker, with a hand near it, and say
“Hey Ducky, go home.” Duck walks there and sits. “Hey Ducky, stop” ends it.

## 3. Let Duck decide

Say “Hey Ducky, turn on automatic go home.” This is off until you ask for it,
because Duck then **starts walking without being told**. Turn it off before you put
Duck on a table or near stairs: “turn off automatic go home.”

Duck leaves when all of these are true:

- the battery stays under 7.2 V for about 10 seconds, measured while standing still;
- it is already standing, with nobody driving it and no other action running.

It never stands up or switches its motors on for this. It tries once, then waits
until the battery has been charged. If it cannot see the marker, it makes a
questioning sound and stays where it is.

## Change the voltage

7.2 V is a starting guess. If Duck runs out before it gets home, raise it. Create
`data/go-home.json` in the app folder and restart the App:

```json
{"auto": true, "volts": 7.4, "marker_id": 1}
```

`volts` can be 6.6 to 7.8. The app's own protection makes Duck sit at 6.0 V, and
Duck then cannot walk until the battery is charged.
