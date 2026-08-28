# gleipnir-swarm

Twenty Gleipnirs in a climbing ring, in mission 8.

```
python make.py ../../../Ace-Combat-X-Recompilation/game
python make.py ../../../Ace-Combat-X-Recompilation/game 60    # or more
```

Fly MS00_08.

## Why mission 8

Because it already has two. That matters more than it sounds.

A placement is a `(class, variant)` pair, and that pair is a subscript into
the *mission's own* type table — a mission can only field the kinds of unit it
lists. MS00_08 lists the Gleipnir at class 1, variant 9, so adding more is
just adding placements. Putting one in a mission that doesn't list it means
adding a type row first, and then everything downstream shifts.

There's no per-mission model list anywhere on the disc, incidentally. The
placements *are* the list: `sub_162EF4` walks every placement at load and
requests one container per distinct result. Place a unit and the game loads
what it needs.

## What the script does that the others don't

It **adds records**. Every other example changes values in place.

Sections in an OMD are addressed by a header of `(count, offset)` pairs, and
the offsets are in 32-bit words. Add a record to section 0 and every section
after it moves, so the entire offset list has to be recomputed. That's
`grow_section`, and it's deliberately separate from `write_section` — mixing
"change a value" and "change the shape" is how you get a count that doesn't
match its rows.

## Deliberate choices in the script

`side_and_scored = 1` — enemy, and *not* scored. Bit `0x80` marks a unit as
counting toward the mission's clear threshold, and in every mission cleared by
a score the number of marked placements is exactly that threshold. Add twenty
scored units and you've changed the objective without meaning to.

`route = 0xFF` — no route, so they hold position. Give them the original's
route index instead and they'll fly its patrol, all twenty in the same line,
which looks worse than you'd hope.

Positions are in 0.2 m units, so the 4,000 radius is 800 m.

## If it doesn't load

`OBJ.OMD` exists once per mission, and the mod replaces by name, so this
replaces the `OBJ.OMD` in *every* mission container it matches. In practice
that's the one you built it from, because the mod loader matches the loaded
record. If you see units in the wrong mission, that's why — region-qualified
replacement is a known gap.
