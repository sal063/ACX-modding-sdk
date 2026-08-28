# Your first mod

Three mods, each harder than the last: change a number, change some text, then
change the game's behaviour with code. About twenty minutes.

This assumes the game is extracted and `pspreco-sdl3.exe` is built. If not,
start with the recompilation repo's README.

Throughout, `<game>` means the extracted game directory — the one with `cdi/`
and `disc.manifest` in it.

## 1. Look before touching

```
cd modding_tools
python acxfmt.py list
```

Thirteen tables. Each is described in a `.toml` under `acx_fmt/schemas/`, and
those descriptions are the same ones the in-game editor uses, so there is no
second copy to drift.

Now an actual aircraft:

```
python acxfmt.py show <game> PL_PARAM.PRM --row 11 --notes
```

Row 11 is the aircraft the game starts you with. That prints 133 fields, each
with a note saying where its meaning came from. A note like `(sub_6E3C8)` names
the function in the binary that reads the field, so the meaning is known.
`inferred from parts` means it was worked out from which upgrade adds to it.
Sixteen floats say they have no reader anywhere, which is a measured result
rather than a gap.

The tools never blur that distinction, and neither should you.

## 2. Change a number

```
cd examples/cheap-jets
python make.py <game>
```

That wrote `<game>/mods/cheap-jets/assets/PL_PARAM.PRM`. Run the game:

```
pspreco-sdl3.exe generated\image.bin game
```

Get to the hangar. Everything costs 1.

`examples/cheap-jets/make.py` is fifteen lines: read the payload, set one field
on every row, write it back. The subtle part is that the writer starts from the
*original bytes* and overwrites only the named fields, so the eight bytes of
slack at the end of the table and every undecoded field survive untouched.

Check it:

```
python acxfmt.py diff <game> PL_PARAM.PRM <game>/mods/cheap-jets/assets/PL_PARAM.PRM
```

42 changes, all `price`. Nothing else moved.

To remove it, delete `<game>/mods/cheap-jets`. Nothing under `<game>/cdi` was
ever written to.

## 3. Change text without restarting

Start the game, get into a mission, and press **F5**.

A window opens with tabs along the top: Aircraft, Weapons, Guns, Windows,
Buttons, Frames, Labels. Click **Labels** — that is `MMES_EN.PRM`, 1243 menu
strings. Type a filter such as `Speed`, find row 470, click the text and retype
it.

Leave the mission and go to the hangar. The new text is there, with no restart.
`MMES_String` recomputes `base + 4 + 32 * index` on every draw, so a label edit
is on screen immediately.

Not every table works that way, and the tabs say which is which:

* **in place** — the engine reads the table directly. Weapons, guns, buttons,
  labels.
* **on reopen** — the engine copies the row when a window is built. Close and
  reopen the menu.
* **on copy** — the aircraft table. See below.

When the result is right, type a name in the mod box and press **Save as mod**.
That writes an ordinary drop-in replacement, identical to what a script would
produce.

## 4. Tune a flight model in the air

Start a mission and press F5. The **Aircraft** tab is already following the
aircraft you are flying; it says `LIVE at 08a8bc18` in green.

Find `thrust` and drag it. The aircraft accelerates differently while you are
flying it.

`Aircraft_Load` copies the 392-byte row into the object at `+600` when the
aircraft spawns, folds the fitted upgrade parts into that copy, and never reads
the table again. So the editor writes both: the table, for the next spawn, and
the live copy, for right now.

One consequence: editing a field overwrites the part bonus **for that field
only**, until the next spawn. The rest of the row keeps its bonuses.

**Rows 40 and 41 are not aircraft.** They are the ceiling and floor the upgrade
parts clamp against, and the editor says so when they are selected.

Sixteen of the row's floats are grey because nothing in the binary reads them.
If you want to test that, `acxplane.py probe` writes a script that watches
exactly those sixteen while you fly.

If you work a field out, add it to `acx_fmt/schemas/PL_PARAM.toml` as a `note`
with `traced = false`, since it was inferred rather than traced to a reader.
Run `python acxfmt.py gen-c <repo>`, rebuild, and it is in the editor for
everyone.

## 5. Write code

Create `<game>/mods/hello/scripts/hello.lua`:

```lua
acx.log("hello from Lua")

local res = acx.sym("Res_GetByName")
acx.log(string.format("Res_GetByName is at %08x, hook=%s",
                      res.addr, res.hook))
```

Run the game. Two lines in the console.

Note that the function was named rather than addressed. There are 655 named
symbols exported from the IDA database, and using names means a mod survives
the database being regenerated. Asking for a name that does not exist raises,
rather than returning zero — a silent zero becomes a write to guest address 0.

```
python acxsdk.py find Menu_
python acxsdk.py hooks --kind indirect --named
```

### Hook something

Add this:

```lua
acx.hook("Res_GetByName", function(ctx)
  acx.log("asset: " .. acx.rstr(ctx.a0, 16))
end)
```

Save the file without restarting. Within half a second the console says
`reloading hello/hello.lua`, and every asset the game asks for by name starts
printing.

That function has 180 direct call sites. The emitter routes direct calls
through the dispatch table, so all of them arrive in your Lua.

The hook returns nothing, so the original runs normally. That is the right
shape for nearly every hook. Returning `false` suppresses the original, and
suppresses it for every other mod hooking the same function, so think before
doing it.

To run *after* the original — to see a result rather than change an argument —
use `acx.hook_after`. Argument registers are not preserved across a call, so
read `ctx.arg0..arg3` there rather than `ctx.a0`.

## 6. Make a button do something

Menus are data. A button with `opens_window = N` opens window N, and a whole
menu tree can be built in `acxfmt.py` without code. What data cannot do is a
*leaf* button, because the engine dispatches those by `(window id, item index)`
in code that has never heard of a new window.

Copy `examples/loudmouth` into `<game>/mods/`. Two files: `menu.lua` is the
layer, `loudmouth.lua` is the mod. Run the game and press buttons.

```
menu: window 6 item 0 pressed
loudmouth: here we go
```

Window 6 is the pre-mission menu; item 0 is Mission Start.

`menu.lua` hooks `Menu_WindowHandler` and watches for the `0x7000000` flag bits
the engine sets when X is pressed on a leaf. Sound, highlight, cursor motion
and input lockout stay the engine's, which is why it keeps working when the
engine does something the mod did not anticipate.

### The ordering trap

`loudmouth.lua` starts with `acx.ready(function()`.

Scripts load in one alphabetical pass, so `loudmouth.lua` runs before
`menu.lua` and `acx.shared.menu` does not exist yet. Anything inside
`acx.ready` runs once, after every script has loaded.

If a script depends on another script, put it in `acx.ready`.

## 7. Edit a mission

```
python acxfmt.py mission <game> MS00_09
python acxfmt.py script  <game> MS00_09
python acxfmt.py units   <game> --mission MS00_09 --list
```

The first prints the objectives, the combat-area box, the placements by side
and the routes. The second is the trigger script as when/then. The third
resolves what each unit actually is, through a four-step chain from the
placement to a model container name.

Then:

```
cd examples/gleipnir-swarm
python make.py <game> 20
```

Twenty superweapons in a ring in mission 8.

That script *adds* records rather than editing them. Growing a section moves
every later section, so the whole header offset list is recomputed — that is
`grow_section`, and it is deliberately a separate operation from editing
values, because conflating the two produces a count that does not match its
rows.

MS00_08 was chosen because it already fields Gleipnirs, so the mission's type
table already names the unit and the model container is already loaded. Adding
a unit *kind* a mission does not have is a bigger job: a type row first, then
placements pointing at it.

## Where to go next

* [mods.md](mods.md) — what a mod folder is, and what goes in it
* [scripting.md](scripting.md) — the full Lua API
* [tables.md](tables.md) — the editor, and the 13 described tables
* [aircraft.md](aircraft.md) — the aircraft workbench
* [text.md](text.md) — dialogue, briefings and menu text
* [formats.md](formats.md) — missions, and describing a new format

## Things that will bite you

**Two mods replacing the same record.** The loader reports it and refuses to
pick:

```
[mod] CONFLICT: cheap-jets and hot-rod both replace PL_PARAM.PRM -- keeping cheap-jets's.
```

The second mod's copy is not loaded, and anything else it ships that depends on
that table will not line up.

**Record names are not unique.** `FIG11H.PMD` exists in two regions and
`MES_450.MES` exists once per language. A replacement matches by name and hits
all of them. `acxrec.py find` reports how many there are.

**`.PMD` and `.PDW` do not hand back a pointer.** For models and textures the
engine swaps the registry entry's two words: `+16` becomes a manager slot index
and the real pointer moves to `+20`. If you are reading the registry from Lua
and getting a small integer where an address was expected, that is why.

**Re-emitting the recompiled C clears `generated/`.** Afterwards:

```
python acxsdk.py gen   <repo>
python acxfmt.py gen-c <repo>
```
