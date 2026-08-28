# ACX Modding SDK

Tools for modding *Ace Combat X: Skies of Deception* as it runs under the
[static recompilation](https://github.com/sal063/Ace-Combat-X-Recompilation).
The game is native C there, so a mod is a folder of files plus, if you want it,
Lua that runs inside the engine.

No game data is included. You supply that from your own disc.

## Documentation

Read in this order if you are new:

| | |
|---|---|
| [docs/tutorial.md](docs/tutorial.md) | first mod, start to finish |
| [docs/mods.md](docs/mods.md) | what a mod folder is and what goes in it |
| [docs/scripting.md](docs/scripting.md) | the Lua API |
| [docs/tables.md](docs/tables.md) | the in-game table editor, and the 13 described tables |

Then whichever applies:

| | |
|---|---|
| [docs/aircraft.md](docs/aircraft.md) | the aircraft workbench, and the flight model |
| [docs/text.md](docs/text.md) | dialogue, briefings and menu text |
| [docs/formats.md](docs/formats.md) | missions, and how to describe a new format |
| [docs/tools.md](docs/tools.md) | every command-line tool |
| [examples/](examples/) | five working mods |

## Requirements

* Python 3.10 or later, and numpy
* the game extracted from your own disc (`tools/isoextract.py` then
  `tools/cdiextract.py` in the recompilation repo)
* a build of `pspreco-sdl3.exe`
* PySide6 and PyOpenGL, for the aircraft workbench only

Everything else ships here. `acxmodel` — the model, texture, animation and
archive library the art pipeline is built on — is part of this repository, so a
clone needs nothing from the recompilation repo except the extracted game and
the executable.

## Five minutes

```
cd examples/cheap-jets
python make.py <game>
```

`<game>` is the extracted game directory, the one containing `cdi/` and
`disc.manifest`. That writes `<game>/mods/cheap-jets/`. Run the game:

```
pspreco-sdl3.exe generated\image.bin game
```

Every aircraft now costs 1 credit. Delete `<game>/mods/cheap-jets` and it does
not. Nothing under `<game>/cdi` was written to.

## What can be changed

**Anything the game loads by name.** Aircraft stats, weapon and gun tables,
models, textures, animations, menu labels, windows, buttons, mission
placements, objectives and the trigger script.

**Records the disc never had.** New assets, new menu windows, more units in a
mission. There are 1024 registry slots and a boot-to-menu session uses about
360.

**Engine behaviour.** Any of the 5292 recompiled functions can be replaced from
Lua. Not a fixed list of hook points.

## What cannot

* **Terrain.** `PMM` and `PMB` are built geometry with no writer. Clone a map
  rather than authoring one.
* **Sixteen floats in the aircraft row.** `PL_PARAM` is fully described and 57
  of its 77 floats name the function that reads them, but 16 have no reader
  anywhere in the binary. That is a measurement rather than a gap in the work;
  `acxplane.py probe` generates a script that watches them in flight if you
  want to test it.
* **Multiplayer.** The HLE surface is ad-hoc. Netplay belongs to the runtime,
  not to modding.

## How replacement works

Every asset is reached through one registry: 1024 entries of
`{ char name[16]; u32 addr; u32 size }`, and `Res_GetByName` returns whatever
pointer is in the entry. Nothing on that path checks where the bytes live or
how many there are.

A mod therefore never touches `REGFILE.CDI`, the archive index or either
manifest. It loads its files into 96 MB of guest memory above the console's own
RAM and repoints one entry. None of the archive's limits apply: not the 2730
index slots, not the 4 MB region ceiling, not the 2048-byte alignment, not the
12-character name limit.

That is also why deleting a mod folder removes the mod completely. There is
nothing to undo.

## The build

`build.py` routes every function call through a dispatch table by default, so a
mod can replace any recompiled function. That costs a load and an indirect
branch per call, which measured under the noise floor of two 90-second runs.

`build.py --no-moddable` builds without it and exists to measure that cost. In
that build, Lua hooks on directly-called functions, the live half of the
aircraft editor and the menu action layer are unavailable; asset replacement
works either way.

## Relationship to the recompilation repo

This SDK targets the runtime in the
[recompilation repo](https://github.com/sal063/Ace-Combat-X-Recompilation) and
generates two files into it: `generated/acx_symtab.c`, the symbol table Lua
resolves names through, and `generated/acx_tables.c`, the field descriptions the
in-game editor reads. See [docs/tools.md](docs/tools.md).

That repo's `docs/formats/` describes the file formats and this SDK is built on
it. Where the two disagree, the schemas here are checked against every copy on
the disc on every run, and the disagreements are listed in
[docs/formats.md](docs/formats.md) with the arithmetic.
