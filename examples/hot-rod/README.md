# hot-rod

Doubles the thrust on row 11 — the plane you start with — and gives it the
Fenrir's top speed.

```
python make.py ../../../Ace-Combat-X-Recompilation/game
python make.py ../../../Ace-Combat-X-Recompilation/game 2    # a different row
```

## You probably don't want this mod

You want the *method*. Building a flight model by editing a file, restarting,
flying, and editing again is miserable. Use F5 instead:

1. Run `pspreco-sdl3.exe`, start a mission.
2. Press F5. The Aircraft tab is already following the plane you're flying.
3. Drag `thrust`. The plane changes under you.
4. When it feels right, type a name in the mod box and hit **Save as mod**.

That writes exactly what this script writes. The script exists so you can see
what "Save as mod" produced, and so you can do it in bulk.

## Speeds are not m/s

One speed unit is **43.2 km/h**. It looks like m/s because `13.8889` shows up
everywhere and 13.8889 m/s is 50 km/h, which is a coincidence that has fooled
at least one document. The factor that works for every constant in the table
is 43.2 — see docs/tables.md for the arithmetic. Altitudes are 0.2 m per unit, so
an `alt_ceiling` of 52,500 is 10.5 km.

The editor shows both, so mostly you can ignore this.
