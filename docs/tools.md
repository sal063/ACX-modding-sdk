# Command-line tools

Six entry points. Every one takes `<game>`, the extracted game directory
containing `cdi/` and `disc.manifest`.

| | |
|---|---|
| `acxrec.py` | pull payloads out of the record stream |
| `acxfmt.py` | read, edit and describe the fixed-stride tables and missions |
| `acxmes.py` | read and write the game's text |
| `acxplane.py` | the aircraft workbench, GUI and headless |
| `acxsdk.py` | query the symbol database, generate its headers |
| `make_spike_mod.py` | build the runtime's own smoke-test mod |

## acxrec.py — records

```
python acxrec.py find    <game> PL_PARAM.PRM
python acxrec.py extract <game> PL_PARAM.PRM out.prm [--region MAIN.bin]
python acxrec.py list    <game> --region MAIN.bin
```

`extract` writes the payload as the engine registers it, which is exactly what
belongs in `mods/<name>/assets/`. `find` reports every copy of a name, which
matters because names are not unique across regions or languages.

## acxfmt.py — tables and missions

```
python acxfmt.py list
python acxfmt.py check   <game>
python acxfmt.py show    <game> PL_PARAM.PRM --row 11 --notes
python acxfmt.py dump    <game> WPN_PRM.PRM out.json
python acxfmt.py apply   <game> WPN_PRM.PRM edited.json mods/mine/assets/
python acxfmt.py diff    <game> PL_PARAM.PRM mods/mine/assets/PL_PARAM.PRM
python acxfmt.py grow    <game> WND_PRM.PRM 56 mods/mine/assets/ --clone 2
python acxfmt.py gen-c   <repo>
```

Missions:

```
python acxfmt.py mission      <game> MS00_09
python acxfmt.py script       <game> MS00_09
python acxfmt.py units        <game> --mission MS00_09 --list
python acxfmt.py grow-section <game> MS00_00 OBJ.OMD 0 2 out/ --clone 2
```

`check` validates every schema against every copy on the disc. `gen-c` writes
`generated/acx_tables.c` into the recompilation repo, which is what the in-game
editor reads. See [tables.md](tables.md) and [formats.md](formats.md).

## acxmes.py — text

```
python acxmes.py list     <game> [--lang EN]
python acxmes.py show     <game> MES_450 [--id N] [--grep TEXT] [--limit N]
python acxmes.py find     <game> "Fenrir" [--lang EN] [--all]
python acxmes.py fonts    <game>
python acxmes.py check    <game> --text "..." [--kind description]
python acxmes.py set      <game> MES_450 4955 --text "..." --out <mod>
python acxmes.py describe <game> --slot 42 --donor 11 --text "..." --out <mod>
```

`show` prints a message the way the format stores it and `set` reads that same
notation back. `check` reports the width of each line in each language, and any
character a font cannot draw. See [text.md](text.md).

## acxplane.py — aircraft

```
python acxplane.py <game>                          the GUI
python acxplane.py <game> --selftest [--deep]      every capability, headless

python acxplane.py show     <game> 11 --notes
python acxplane.py envelope <game> 2
python acxplane.py loadout  <game> 11
python acxplane.py surfaces <game> 2 --pitch 100
python acxplane.py newslot  <game> --name XFA-27 --out <game>/mods
python acxplane.py probe    <game> --out probe.lua
python acxplane.py fields   <game>
python acxplane.py export   <game> 2 --out art/
python acxplane.py export   <game> 2 --lod P --format gltf --out art/
```

`export` writes an aircraft's art back out as glTF, one file per level of
detail, named for the record each came from:

```
6 level(s) of detail written
  FIG02P.glb        13 bones    1016 tri   18 mounts  4 clip(s)
  FIG02H.glb        28 bones    1580 tri    0 mounts  4 clip(s)
  FIG02K.glb         1 bones     982 tri    0 mounts  4 clip(s)
```

Separate files rather than one, because the levels do not share a skeleton —
`FIG02P` has 13 bones and `FIG02K` has one — so each file imports back on its
own where a merged one could not. The Art tab has the same thing behind
`every level of detail, one file each`.

The GUI needs PySide6 and PyOpenGL; nothing else here does. `--selftest` runs
42 checks without a display, `--deep` adds two that build the window offscreen.
See [aircraft.md](aircraft.md).

## acxsdk.py — symbols

```
python acxsdk.py stats
python acxsdk.py find  Res_Get
python acxsdk.py at    0x089c6f64
python acxsdk.py hooks --kind indirect --named
python acxsdk.py gen   <repo>
```

`gen` writes `generated/acx_symbols.h` and `generated/acx_symtab.c` into the
recompilation repo. That symbol table is what lets Lua name a function instead
of hard-coding an address.

`acxsdk.py stats` reports 5462 functions, of which 5292 are recompiled: 604
are reached only through a pointer, 1632 through both, and the rest by direct
call. A moddable build makes all of them hookable.

Regenerating the database itself needs IDA open on `EBOOT.elf`:

```
py_exec_file acx_sdk/ida_export.py     # writes acx_symbols.json
python acxsdk.py gen <repo>
```

That also writes `acx_sdk/acx_strings.json`, the string table lifted out of the
binary. It is game text, so it is not distributed and `.gitignore` keeps it
local; `find --kind strings` says so when it is absent.

## After re-emitting the recompiled C

`recomp/emit/emit_c.py` clears `generated/`, so both generators have to run
again afterwards:

```
python acxsdk.py gen   <repo>
python acxfmt.py gen-c <repo>
```

## Packages

The command-line tools are thin; the work is in the packages, and all of it is
importable.

| | |
|---|---|
| `acx_rec` | the record stream and the archive index |
| `acx_fmt` | schema loading, the table codec, the OMD section reader |
| `acx_mes` | `.MES` banks, `.TTL` fonts, width measurement, glyph folding |
| `acx_plane` | project model, build, OpenGL viewport, Lua emitter |
| `acx_sdk` | the symbol database and its IDA exporter |
| `acxmodel` | `.PMD` `.PDW` `.ANM` `.MPD` `.PRM`, the archive, glTF in and out |

`acxmodel` is the library everything to do with art goes through, and it ships
here rather than being borrowed from the recompilation repo. It also has its
own command line and selftest:

```
python -m acxmodel --help
python -m acxmodel selftest <game>
```

Three more tools come with it:

| | |
|---|---|
| `acxmods.py` | install and remove `.acxm` mods in an extracted tree |
| `acxreindex.py` | rewrite the archive index so records can change size |
| `acxmodelview.py` | a standalone model viewer |
| `io_scene_acx/` | a Blender add-on for the same formats |
