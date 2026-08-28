# Examples

Five mods. Each folder is self-contained; read the README in it.

| | what it changes | needs |
|---|---|---|
| [cheap-jets](cheap-jets/) | every aircraft costs 1 credit | one field |
| [hot-rod](hot-rod/) | doubles thrust on your starting plane | the flight model |
| [callsigns](callsigns/) | renames the six hangar stat bars | menu text, all 7 languages |
| [loudmouth](loudmouth/) | logs menu presses, runs code on a button | Lua |
| [gleipnir-swarm](gleipnir-swarm/) | twenty superweapons in mission 8 | mission placements |

Roughly increasing order of difficulty. `cheap-jets` is fifteen lines;
`gleipnir-swarm` adds records to a section and rewrites a header.

## Why most of them are scripts

Four of the five ship a `make.py` rather than the mod itself. A `PL_PARAM.PRM`
mod is 16,476 bytes of Namco's aircraft table with four bytes changed per row —
shipping that would be shipping the game's data. The script builds it from
*your* copy instead.

`loudmouth` is Lua, so it is source only; copy the folder.

## Running one

```
cd cheap-jets
python make.py ../../../Ace-Combat-X-Recompilation/game
```

Then run `pspreco-sdl3.exe`. To uninstall, delete the folder under
`game/mods/`.

Do not install `cheap-jets` and `hot-rod` together: they both replace
`PL_PARAM.PRM`, so the loader keeps the first and reports that it dropped the
second.
