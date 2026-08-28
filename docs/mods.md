# Mod anatomy

A mod is a folder. Put it in `<game>/mods/` and run the game.

```
<game>/mods/<name>/
    assets/     replace a record the disc already has, at any size
    new/        add a record the disc never had
    scripts/    *.lua, reloaded when saved
```

Nothing is written to `<game>/cdi`. The archive, its index and both manifests
are never touched, so a mod cannot corrupt an install and deleting the folder
removes the mod.

Run the mod-hosting build:

```
pspreco-sdl3.exe generated\image.bin game
```

A `--no-moddable` build still loads assets and scripts, but cannot hook
functions the engine calls directly. See [scripting.md](scripting.md).

## assets/ — replacing a record

The filename is the record name. The contents are the payload **as the engine
registers it**: past the record's size dword, and already inflated if the
original was `DEF.`-wrapped. Extract one with:

```
python acxrec.py find    <game> PL_PARAM.PRM
python acxrec.py extract <game> PL_PARAM.PRM mods/mine/assets/PL_PARAM.PRM
```

The size does not have to match the original. Replacements live in a 96 MB mod
heap above the game's own memory, so a larger texture costs the engine's 18 MB
pool nothing.

### Record names are not unique

`FIG11H.PMD` exists in two regions. `MES_450.MES` exists once per language, and
so does every other `.MES`. A replacement matches by name and will be applied to
all of them.

For a texture or a model that is usually what you want. For text it is not: a
glyph cell means a different character in each of the seven fonts, so an English
edit shipped this way corrupts the other six languages. `acxrec.py find` reports
how many copies exist, and [text.md](text.md) covers the way around it.

## new/ — adding a record

Same file convention. The loader allocates a resource id from 4096 upward — the
disc uses 0..3929 of 16384 — and appends a registry entry, so both
`Res_GetByName` and `Res_GetById` resolve the new name.

There are 1024 entry slots and a boot-to-menu session uses about 360, so roughly
660 are free. That is the real budget for new content.

Appends are made at `CDI_RegistryInit`, so they land in the root scope and
survive the scope pushes and pops that happen as regions load.

## scripts/ — Lua

One shared Lua state. Each script gets its own environment, so an accidental
global cannot break another mod, but reads fall through to the real globals, so
a mod can publish a table for another to read.

Scripts reload within half a second of being saved. A reload replaces that
script's handlers rather than adding a second copy.

`io` and `os` are open. A Lua mod is as trusted as a native one.

Full API in [scripting.md](scripting.md).

## Conflicts

Two mods replacing the same record is reported, not resolved:

```
[mod] CONFLICT: cheap-jets and hot-rod both replace PL_PARAM.PRM -- keeping cheap-jets's.
[mod]           hot-rod's PL_PARAM.PRM is NOT loaded; anything else it ships
[mod]           that depends on it will not line up. Remove one.
```

The first mod loaded wins and the second's copy is dropped. Silently picking a
winner would leave an install nobody can explain, and the second half of a mod
whose table was dropped will misbehave in ways that look unrelated.

The same rule applies to two mods adding the same name under `new/`:
`Res_GetByName` returns the first match, so the second would be unreachable.

## Things that catch people out

**Models and textures do not hand back a pointer.** For a `.PMD` (class 0) or
`.PDW` (class 1) the engine swaps the registry entry's two words when it
registers: `+16` becomes a model or texture manager slot and the real pointer
moves to `+20`. So `Res_GetByName` on a model returns a handle. Only class
`0xFF` records — `.PRM`, `.OMD`, `.MES` and the rest — keep an address at `+16`.

```
slot 32 = MODNEW.PDW    addr=00000020 size=167876480   <- slot 0x20, then pointer
slot 33 = MODTEST.PRM   addr=0a01ac80 size=64          <- address, then size
```

**Re-emitting the recompiled C clears `generated/`.** After running
`recomp/emit/emit_c.py`, regenerate both of this SDK's outputs:

```
python acxsdk.py gen   <repo>
python acxfmt.py gen-c <repo>
```

**A mod folder is not a package.** There is no manifest, version or dependency
system. Load order is alphabetical, which is what `acx.ready` exists to work
around; see [scripting.md](scripting.md).
