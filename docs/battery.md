# Battery level, low-battery calls and going home

Ducky can tell you roughly how full its battery is, and it asks for a charge in time.

| Battery | What Duck does |
| --- | --- |
| Any time | Answers “Hey Ducky, how much battery do you have?” |
| About 40 % | Says “I need a charge.” With automatic go-home on, it then walks to its station, sits and says “Please charge me” |
| About 35 % | Sits down where it is and says “Please charge me.” |
| 6.6 V or less | The app's own protection plays its warning, sits Duck down and releases the motors |

**Duck does not charge by itself.** Turn the power switch off, then plug in the
8.4 V charger. Keep the switch off while it charges.

On a real Duck the battery question and “go home” worked. The low-battery calls and the
automatic walk home have only been tested in simulation.

## Install

Follow [marker-navigation.md](marker-navigation.md) and run its installer. If you
installed marker walking earlier, run the installer again. The battery features
work without printing any marker.

## Good to know

- The percentage is an **estimate from the battery voltage**, good to about 10 points.
  It is measured only after Duck has been still for a few seconds, because walking
  pulls the voltage down. After a start, the first value takes about 15 seconds.
- Duck says each sentence once per discharge and sits by itself once. It starts
  again when the battery is above about 70 %.
- 40 % and 35 % are only about 0.04 V apart, less than Duck can measure reliably. The
  two calls can come right after each other. A walk home that has started is not interrupted.
- It sits only from a steady stand, and not while a gamepad or the cockpit is driving.
  It never switches the motors on for this.
- “I need a charge” replaces the App's own charge reminder while voice chat is connected,
  because playing that reminder would end a walk home.
- The spoken calls are in English, and they need voice chat to be connected. They were
  made with SVOX Pico (`pico2wave -l en-US`).

If the percentage is clearly wrong, create `data/battery.json` in the app folder and
restart the App. `offset_v` (-0.5 to 0.5) is added to the measured voltage; a higher
value gives a higher percentage:

```json
{"offset_v": 0.1}
```

## Walk to the charging station

1. Get [walking to a marker](marker-navigation.md) working first, with marker 0.
2. Print [ducky-marker-1.pdf](ducky-marker-1.pdf) at **100% / actual size**. This is
   the home marker. Tape it flat and upright at the height of Duck's camera, with about
   60 cm of clear floor in front. Duck stops about 35 cm away.
3. Stand Duck on the floor about 1 m from the marker, with a hand near it, and say
   “Hey Ducky, go home.” Duck walks there and sits. “Hey Ducky, stop” ends it.

To let Duck go by itself at about 40 %, say “Hey Ducky, turn on automatic go home.”
This is off until you ask for it, because Duck then **starts walking without being
told**. Turn it off before you put Duck on a table or near stairs. If it cannot find
the marker, it stays there, and sits down at about 35 %.

To switch Duck off safely by voice, see [shutdown.md](shutdown.md).
