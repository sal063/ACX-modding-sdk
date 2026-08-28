# Aircraft

`acxplane.py` is a workbench for one aircraft: its stats, its loadout, its
skin, its model, its animation, and the mod folder that carries all of that
into the game.

```
python acxplane.py <game>                 the GUI
python acxplane.py <game> --selftest      every capability, no display needed

python acxplane.py show     <game> 11 --notes    one row, decoded, with evidence
python acxplane.py envelope <game> 2             top and stall speed by altitude
python acxplane.py loadout  <game> 11            the five slots, resolved
python acxplane.py surfaces <game> 2 --pitch 100 what the .MPD mixer drives
python acxplane.py newslot  <game> --name XFA-27 --out ../game/mods
python acxplane.py probe    <game> --out probe.lua
python acxplane.py fields   <game>               the decode, as a table
```

The GUI is a shell. Everything it does, `acx_plane/` does headlessly, which is
what `--selftest` exercises.

---

## The window

```
+----------+--------------------------------------+---------------------------+
| roster   |  LOD P  livery 0  [x]sockets []bones |  Stats Loadout Art        |
|  0 FENRIR|                                      |  Surfaces Slot Text Build |
|  2 F-22  |                                      |                           |
| ...      |            3D viewport               |  every one of the 392     |
| 40 parts |     orbit / pan / dolly              |  bytes, grouped, with the |
|    CEILING                                      |  engine arithmetic beside |
| 41 parts |                                      |  it                       |
|    FLOOR +--------------------------------------+                           |
|          | pitch ====o==== 50  roll ===o=== 50  |                           |
+----------+--------------------------------------+---------------------------+
  FIG02P  13 bones  1016 triangles  18 mount points  4 clips
```

**Drag the pitch slider and the elevators move.** That is not a preview
animation — it is `FIG02.MPD` running. `Anim_BlendEval` (`0x1b1ce8`) maps the
control inputs through each mixer slot's five terms onto a 0..1 value, and that
value seeks the aircraft's own clip for the bones the slot names. The Surfaces
tab shows the same numbers as a table, and says which rules will *not* move
anything and why: a control surface deflects only when a bone of that name
exists, the clip moves it, and geometry is skinned to it. Get the first two and
skip the third and the aircraft flies with a working, invisible elevator.

Hardpoints are drawn in orange when the current loadout will look them up, grey
when nothing will. `WEP12_00` is the rail for row 12 of `WPN_PRM`, found by
name (`sub_1F10E4`), so changing a weapon changes which rails matter.

---

## PL_PARAM, decoded

The 392-byte row is 100% described, and 100 of its 133 fields have a traced
reader. The description lives in `acx_fmt/schemas/PL_PARAM.toml`, which is also
what `gen-c` turns into the tables the in-game **F5** editor reads, so there is
one copy and no drift.

### How it was done

`Aircraft_Load` (`sub_69BD8`) copies row *i* to `object+600` and caches that
address at `object+992`; `Player_FlightFSM` (`sub_63ADC`) also keeps it in the
global `g_PlayerFlightRow` and hands it to every stage of the update as its
third argument. So the question "who reads this float" is answerable: the
pointer was propagated through the whole call graph from all five ways the
engine reaches a row —

* `object+992`, the aircraft's own cache;
* `g_PlayerFlightRow`, the global the flight model is handed;
* `unk_287C18`, the static copy the replay path fills;
* `g_HangarPlParamRows`, the hangar's cached `PL_PARAM + 4`;
* any register produced by `table + 392*i`

— recording every load and store off it, following MIPS delay slots and
tracking the bias so `addiu rX, rRow, 0x38` still counts.

Of the row's 77 floats, 57 have a traced reader and 16 have none: nothing in
the binary touches them, and `Aircraft_ApplyParts` does not clamp them either,
so no fitted part moves them. The remaining 4 are inferred from the upgrade
part that modifies them, and the schema marks them as inferred rather than
traced.

### The control pipeline

Each axis runs the same three-stage filter, the middle one being `sub_77998`:

```
target  = stick * authority * rate
current = approach(current, target, response, damping)
delta   = (current - coupling * flow_angle) * dt
```

`authority` is `object+212`, which `Aircraft_ControlAuthority` builds out of
the speed and `+44 / +48 / +52`; `response` divides the target to give the
approach step, so **larger is slower**; `damping` is the fraction of the
overshoot shed per frame.

| axis | rate | negative | response | damping | flow coupling | reader |
|---|---|---|---|---|---|---|
| pitch | `+56` | `+60` | `+64` | `+68` | `+76` (AoA, `+72` alignment) | `Aircraft_PitchAxis` |
| yaw | `+80` | — | `+84` | `+88` | `+96` (sideslip, `+92` alignment) | `Aircraft_YawAxis` |
| roll | `+100` | — | `+104` | `+108` | — | `Aircraft_RollAxis` |
| bank turn | `+128` | — | `+112` | `+116` | `+136` at low speed | `Aircraft_BankTurn` |
| bank climb | `+132` | — | `+120` | `+124` | — | `Aircraft_BankTurn` |

The magnitudes confirm the reading on their own: on the F-22 roll comes out at
238 deg/s, pitch at 60 and yaw at 6, which is the right shape for an aircraft
and the wrong shape for any other assignment of those three fields. `+56` and
`+100` are independently confirmed by `sub_4A2C4`, which divides the replay's
live pitch and roll rates by exactly those two.

`sub_6DA4C` borrows the yaw triple for pitch when the pitch axis carries the
AI's out-of-band flag (`|value| > 6.25`, with ±5.0 subtracted back off), which
is why `+80..+88` is described as a rate block rather than as "yaw only".

### What changed against `PRM.md`

`PRM.md` ends its float table with *"the way to find out what one does is to
change it and fly"*. The following fields were resolved statically instead.

| offset | `PRM.md` said | it is |
|---|---|---|
| `+24` | 13.8889 on all 42 rows, no reader found | the **settle speed** at sea level. `Aircraft_SettleSpeed` lerps `+24 -> +32` by altitude into `object+176`; above it drag stops pulling you back and the aircraft stops sinking. The free-flight override writes 450 km/h here against 800 for vmax and 150 for vmin, which is what identifies it |
| `+44` | `accel_speed_margin` | the margin **below the stall speed** where control authority starts ramping, in `Aircraft_ControlAuthority` as well as in the integrator |
| `+48` | roll rate (inferred from parts) | the **speed span over which control authority ramps 0 → 1**. Smaller is better. `Air Gripper` taking 0.4 off it is a handling part making the aircraft controllable sooner, which is what that part is called |
| `+52` | — | extra authority near the stall **or near the ground** |
| `+56` | `g_rate_divisor` | the **pitch rate**. The integrator divides the live pitch rate by it to get the G bucket, which is what made it look like a divisor |
| `+60` | pitch rate (inferred) | the multiplier on the **negative** half of the pitch axis: pushing over is weaker than pulling |
| `+64` / `+68` | — | pitch response and damping |
| `+72` / `+92` | — | how fast the nose swings onto the **velocity vector** — the weathervane terms, from `Aircraft_FlowAlign` |
| `+76` / `+96` | a pitch/trim term (inferred) | **angle of attack and sideslip fed back** into the commanded rate. Exactly 1 degree and 1.3333 degrees, on all 42 rows |
| `+64`/`+104` | acceleration response, paired with `+104` (inferred) | pitch and roll response; they move together under a part because they are the same field of two axes |
| `+108` | yaw stability (inferred) | roll damping |
| `+112`..`+136` | — | the bank-induced turn and climb, and the sink below the settle speed |
| `+164`..`+172` | — | the **gun muzzle**, in model space. `Aircraft_BuildHitShape` adds it to the `+290` preset and writes the result to `object+480` |
| `+216`..`+287` | — | **six collision probes**. `Aircraft_BuildHitShape` packs them into `object+384` and `sub_7015C` sweeps those, not the mesh, against the world every frame |
| `+290` | u16, "0, or 257..264" | a u8 **gun muzzle preset**, 0..8, with a separate flag byte at `+291`. Presets 7 and 8 are twin cannon: `Aircraft_FireGun` alternates a second barrel and `sub_4F1E4` range-checks the pair as `(this - 7) < 2` |
| `+298` | — | selects which `.PMD` locator an effect rides: `MODE0` when set, `MODE1` when clear (`sub_50238`) |
| `+316` | s32, "32 on 41 rows" | **800** — the cannon rounds, shown as hangar gauge 0. `sub_BB688` reads only its low byte, which is where the 32 came from |
| `+322` / `+323` | a 0..100 pair, which is which not traced | **air-to-air and air-to-ground**, in that order. Three functions agree: `Hangar_FillAircraftPanel` adds them to bars 2 and 3, `sub_162CC` adds them for the loadout-suitability message, and `Aircraft_LockOn` turns the sum into the lock-on cone |
| `+360`..`+367` | `+360` "29 in every row", `+361` "gun rounds" | a **sixth 8-byte weapon group**, with exactly the layout of slots 0..4 and clamped by rows 40/41 the same way (100 / 100 / 9,999,999). Every loop that walks the slots stops at five, so it is inert — but it is not two unrelated bytes |
| `+376..+381` | the six hangar bars | still the six bars, and bars 2 and 3 are **not** decoration: `Aircraft_LockOn` turns `(bar + the equipped weapon's bonus) / 20` into the lock-on cone in degrees and into the reticle slew rate, and `Aircraft_FireGun` passes them to the gun |

Sixteen floats — `+140..+160` and `+176..+212` — have no reader. They are
listed in the schema with their measured ranges and a note saying so.
`acxplane.py probe` writes a Lua script that watches those sixteen in flight,
so the static result can be tested.

---

## Adding an aircraft

Two routes.

### Replace a row

Take over one of the forty. New model, new skin, new clips, new stats, new
name, new loadout — all of it works today and none of it needs anything from
the runtime. What you do not get is a forty-first entry in the hangar; you get
a different aircraft where an old one was.

```
python acxplane.py <game>            # Slot tab -> "replace this row"
```

### Add a roster slot

```
python acxplane.py newslot <game> --row 42 --donor 2 --name XFA-27 \
                   --out ../Ace-Combat-X-Recompilation/game/mods
```

The **data half** is ordinary:

```
rows 0..39   the shipped aircraft, untouched
row  40      the parts CEILING, untouched, hangar_order 0
row  41      the parts FLOOR,   untouched, hangar_order 0
row  42      the new aircraft,  hangar_order 41
row  43      the sentinel,      hangar_order -1
```

Rows 40 and 41 stay exactly where `Aircraft_ApplyParts` addresses them by byte
offset — `PL_PARAM + 4 + 392*40` and `+ 392*41` — so the upgrade system is
untouched and needs no patch. What moves is the `-1`: it used to sit on row 40
and stop `Aircraft_RowForHangarSlot` there, and now it sits past the new row.
`MMES` grows and gets the names at `762 + i` and `351 + i`; `WND_PRM` row 11
and its `WND_ITEM` group each gain an entry.

Two things are not data.

**`Menu_BuildAircraftList` walks exactly forty hangar positions.** The
forty-first entry exists and `Aircraft_RowForHangarSlot` resolves it to the
right row, but the loop never styles it.

**The profile has no room to own it.** `Menu_LiveInput` moves the cursor with

```c
if (++cursor == window[46]) cursor = 0;          /* WND_PRM +18, the item count */
if (!(itemflags & 8) && !(itemflags & 4)) break; /* skip hidden and greyed */
```

so it steps over any item flagged 4, and `Menu_BuildAircraftList` flags 4 on any
aircraft the profile does not own. Ownership is

```c
Config_TestUnlock(cfg, i, mask)  =  *(u16 *)(cfg + 850 + 2*i) & mask;
```

— `unlockFlags[40]`, with `fittedPart[7][5]` at `cfg+930` immediately after it.
For row 40 or beyond the test reads into the fitted-parts bytes, and
`Config_SetUnlock` / `Config_ClearUnlock` **write** there. So the entry draws,
correctly greys itself, and the cursor is correctly right to skip it.

`adding-aircraft.md` solves that by relocating the array, which changes the save
format and is its milestone M3. This does not: the generated script answers the
three accessors out of a Lua-side table for rows past the shipped forty and
suppresses the two writers, so nothing is written into the config object at all.
A stock save stays a stock save, and a modded aircraft's ownership lives with
the mod, so deleting the mod does not leave a profile claiming to own an
aircraft that is no longer installed.

```lua
M.unlock[M.slot] = 0x0003 | 0x0070 | 0x0300   -- available, owned,
                                              -- three liveries, both specials
```

`adding-aircraft.md` treats that as a binary patch, on the grounds that
`qol_override` only sees indirect calls. **That is no longer true.** `build.py`
routes every call through the dispatch table, so any of the 5,292 recompiled
functions can be hooked, and this one is reachable from a script. So the tool
writes Lua instead of a patch list:

```lua
acx.hook_after("Menu_BuildAircraftList", function(ctx)
  ...
  for pos = 40, M.roster_size - 1 do
    local row = acx.call("Aircraft_RowForHangarSlot", base, pos)
    if row == 0xFFFFFFFF or row > 127 then break end
    acx.call("Menu_ItemClearFlags", list, 15, pos + 1)
    if acx.call("Config_TestUnlock", cfg, row, 2) ~= 0 then
      ...
```

That is one more turn of a loop the engine has already run, through the
engine's own `Menu_ItemSetFlags` and `Config_TestUnlock`. Nothing is
reimplemented.

The same script carries `M.relocate_clamps(ceiling, floor)`, which the default
layout does not need but the other arrangement — the aircraft in row 40 and the
clamps pushed to 41/42, the one `adding-aircraft.md` describes — does. It swaps
the two rows `Aircraft_ApplyParts` looks at for the real ones for the duration
of the call and puts them back afterwards.

**This needs the mod-hosting build.** Under `--no-moddable` only indirect calls
honour hooks, and the script says so in the console rather than failing quietly.

### Art for a new slot

`FIG40` — `NULLFIG` in the string table — ships all twelve regions, all six
model sets, its own sound bank and gallery texture, and its name slots are
already reserved. `FIG40P` is finished art: a higher-detail Fenrir, 14 bones,
1,713 triangles, 7 of 7 control-surface rules moving geometry.

**The other five sets are not.** `FIG40H/K/A/G/F` are rooted `FIG01H`.. —
Typhoon placeholders at roughly half the size — so an aircraft cloned from
`FIG40` changes shape *and* livery every time the camera switches level of
detail, and its framing is computed off a 75.9-unit `P` model that then becomes
a 42.3-unit `H`. Its hardpoints are generic too, `WEP00_*` and `WEP02_*` only,
so a loadout copied from a real aircraft has no rails to hang on and the thing
flies with guns.

So a new slot borrows **the donor's** art by default, whose levels of detail
agree with each other and whose rails match the loadout that came with it.
`FIG40` is still offered, labelled, for anyone who wants the one good `P` set
and is going to import the rest — which the Art tab does.

---

## Text

The blurb under the aircraft in the hangar, the shop and the livery screen. The
Text tab types it and measures it, live, in all seven languages at once —
because the game does not wrap, and a line that overruns runs off the right of
the screen with no indication from inside the game that anything is wrong.

```
language  line  width     what the font makes of it
JP        0     61 / 83   ':'->'：'
JP        1     92 / 83   ','->'，'; runs off the box        <- red
EN        0     60 / 83
EN        1     91 / 83   runs off the box                   <- red
```

83 is measured, not guessed: over all 840 shipped descriptions — 40 rows × 3 id
bases × 7 languages — every one is exactly two lines and the widest is 83.

**A character the font cannot draw is a real limit, not a warning.** The atlas
holds one cell per glyph and no more; English has 198 and Japanese 1,358, and
the Japanese font has no ASCII comma, colon or apostrophe. Where a stand-in is
derivable from the character itself — a comma widened to `，` — the tab
substitutes it and says so; where nothing is, that language keeps the donor's
words rather than showing a wrong glyph.

### Why the description is not written into MES_450

Three separate things block the obvious approach, and the mod ships its own bank
per language instead — `ACXD_EN.MES` and friends, added through `new/` — with
the script redirecting both arguments of `Menu_ShowMesString`.

1. **The id space only works for forty rows.** The hangar draws the blurb at
   `4954 + row`, the shop at `5852 + row` and the livery screen at `4913 + row`.
   `4913 + 42` is 4955, and so is `4954 + 1` — the Typhoon. Past forty rows the
   three bases overlap and the id alone no longer says which screen asked.
2. **`MES_450.MES` is not a unique record name.** All seven language containers
   hold one and `modloader.c` matches a replacement by name, so a replacement
   lands on all seven — and glyph cell 74 is a different character in each font.
3. **The id is live.** `4954 + 42` is 4996, a real multiplayer string. Writing
   there is the same mistake that first made the new slot's description read
   *"Waiting for a response from other player(s)"*.

The base is recovered from the **return address** instead: all five call sites
are in `sub_162CC` and each uses exactly one base. The bank is picked by
`Config_Language` (`sub_94A0`, the byte at config+332). Nothing in `MES_450` is
touched, in any language.

The button prompt at the bottom of the blurb — `OK:[][] / Cancel:[]` — is kept
verbatim, icons and stored width included, because those icons come from a
different atlas and their pixels are inside the width. That falls out of the
format rather than being special-cased: see
[text.md](text.md).

### `acxmes.py`

The same machinery without the GUI, and for any bank rather than just the
descriptions. Full reference in [text.md](text.md).

```
acxmes.py list    <game>                     every bank, its ids, its container
acxmes.py show    <game> MES_450 --id 4955   one message, as the format stores it
acxmes.py find    <game> "Fenrir" --all      search, in one language or all seven
acxmes.py fonts   <game>                     cell counts, and what ASCII is missing
acxmes.py check   <game> --text "..."        width per line per language
acxmes.py set     <game> MES_450 4955 --text "..." --out <mod>
acxmes.py describe <game> --slot 42 --donor 11 --text "..." --out <mod>
```

`show` prints what `set` reads back:

```
[4955]  tag 66  hold 180  3 line(s)  (prompt line kept on edit)
    75  [ Typhoon ] Computer-controlled operation of its control surfaces gives it
    59  exceptional agility at both supersonic and subsonic speeds.
    21* OK：\i{B}\i{C} / Cancel：\i{D}
```

`*` marks a line whose width covers an icon and is therefore kept as authored.
`set` warns, loudly, about the seven-records-one-name problem above; `describe`
is the way around it.

---

## Import

The viewport shows what will ship: an import is run through the real build
pipeline and laid over the stock archive, so the model in the window is the
record the mod will carry. The status line says `[imported]` or `[stock]`.

For a new roster slot the art is read from whichever aircraft is being borrowed
from and written to the new row's own records, overriding what `_clone_assets`
copied there. The donor aircraft is never replaced, and a level of detail the
import does not cover keeps the clone.

**Model.** glTF 2.0 in, through `acxmodel`'s importer and the four writers.
The one decision that turns a mesh swap into a rig swap is whether the file
brings its own skeleton: a file exported from this toolkit answers no, so every
level of detail keeps the skeleton it shipped with and the control surfaces
keep working for free. Anything else answers yes, and then the clips and the
`.MPD` node ids are rewritten to match — which is what keeps the elevator mixer
pointing at the elevator.

`G` is the landing gear and `F` a one-triangle marker, so neither is in the
default level-of-detail set. Putting a fuselage in `G` parks a second aircraft
where the wheels go.

**Skin.** PNG in, quantised to 256 colours with alpha carried as a fourth
dimension — these textures use alpha for canopy glass and for the cut-outs on
ordnance, and a quantiser that ignores it collapses an opaque and a transparent
pixel of the same colour into one entry. Width must be a multiple of 16 and
height a multiple of 8, which is the PSP's swizzle block.

**Animation.** Clips come in with the glTF and go out as `.ANM` at 60 fps. When
the skeleton stays the aircraft's own, its clips are retargeted rather than
replaced; when it does not, they are rebuilt against the new one and the mixer
is renumbered.

A glTF does not have to carry a skin for its animation to arrive. Exports of a
mesh with object-level animation, or of a rig without its armature, have no
`skins` array, and the importer then reads the animation against the donor's
own bone table by matching node names. The build says so:

```
! wing.glb: no skin in the file, so its animation was read against FIG02's bones by name
```

An animation that still matches nothing is reported rather than dropped
quietly, since a missing clip otherwise looks like the importer not having read
the file at all.

**Export.** `export this aircraft as glTF` writes what is on screen, clips
included, in whichever container the filename asks for: `.glb` is
self-contained, `.gltf` writes a sidecar `.bin`. `every level of detail, one
file each` writes all six, named for the record each came from; they are
separate files because the levels do not share a skeleton, so each one imports
back on its own where a merged file could not.

Round-tripping an aircraft through it is the strongest check the pipeline has —
FIG02P comes back with its 13 bones, 18 mount points and all four clips, and no
warnings.

### Transplanting a model onto another aircraft

The aircraft do not share bone names. Only `BODY` and `HACH` are common to all
41: the F-22 has `ELVL` and `ELVR`, aircraft 11 has `ELV`, aircraft 36 has
`ABKL1` and `ALRL`. So a `FIG##.MPD` mixer is written for one specific
skeleton, and importing one aircraft's model onto another used to leave the
target's mixer addressing bones the new model had never had — every slider
dead, with the reason buried in a warning.

Name matching cannot fix that: `ELVL` and `ELV` are different spellings of the
same idea and guessing between them would be worse than not guessing. So the
mixer travels **inside the glTF**, in `extras.acx_mpd`, along with the node
order it was authored against. A model imported anywhere brings its own control
surfaces, and the importer rebuilds the node ids against whatever skeleton is
written.

Clips are matched by **role** rather than by name for the same reason. A clip
exported from FIG02 is called `FIG02P00.ANM`, and the record it has to fill on
FIG11 is `FIG11P00.ANM`; matching on the name found nothing, so the target's own
clip was retargeted instead — and it has no node for the new bones, so every
control surface held a bind pose while the mixer reported itself fully bound.
`P00` is the same clip of the same level of detail whichever aircraft it came
from.

Sixty random cross-aircraft transplants keep every control-surface rule bound,
and the sliders move the model in all of them.

The clip list marks which clips an import replaced. A record keeps its name
when its contents change, so an imported animation still reads as
`FIG11P00.ANM` and would otherwise look like the old aircraft's.

Names are also matched by meaning rather than by spelling, so a rig exported
through Blender, Mixamo or by hand — `Armature|ELVL`, `mixamorig:ELVL`,
`Bone_ELVL`, `ELVL.001` — binds as the rig it is. That is a fallback: an exact
match always wins, and a normalised match is only taken when it is unambiguous
on both sides.

---

## What comes out

```
game/mods/<name>/
    assets/     PL_PARAM.PRM, MMES_*.PRM, WND_*.PRM, FIG##*.PMD/.ANM/.PDW/.MPD
    scripts/    <name>.lua
```

That is the layout `runtime/hle/modloader.c` walks. Each file is the asset as
the engine registers it: past the record's size dword, and already inflated if
the original was `DEF.`-wrapped. Everything here writes exactly that, so a file
can also be produced by hand with `acxrec.py extract`.

`write .acxm` packs the same thing as one file for `acxmods.py` to install.

---

## Gates

`python acxplane.py <game> --selftest [--deep]` prints `ok`/`FAIL` with counts:

```
ok   PL_PARAM schema covers the whole row           100% of 392 bytes, 110 named, 100 traced
ok   PL_PARAM round-trips byte for byte             42 rows
ok   speed envelope matches the documented F-22 figures 1,582 km/h sea level, 3,064 km/h at 8.5 km
ok   the Fenrir still tops out at 4,223 km/h        4,223 km/h
ok   roll is the fastest axis and yaw the slowest   roll 238, pitch 60, yaw 6 deg/s
ok   the hangar scan finds forty aircraft with no gaps 40 positions, sentinel at row 40
ok   MMES bases resolve                             762+2='F-22'  384+24='XMAA'  470+1='Air-to-Air'
ok   a stat mod changes exactly the fields it was given 6 field(s), all on row 11
ok   it emits a script                              7233 bytes of Lua
ok   the new table keeps the clamp rows where sub_678A0 looks 44 rows, ceiling 999,999
ok   the scan reaches the new row                   position 40 -> row 42
ok   the menu tables gained an entry                MMES_EN.PRM, PL_PARAM.PRM, WND_ITEM.PRM, WND_PRM.PRM
ok   the slot mod emits the runtime half            roster + clamp hooks
ok   it replaces the list cursor so entry 40 is reachable sub_12D474 is a fixed 2x20 grid; the script supplies N columns
ok   a new row gets its own FIG## asset set         54 record(s) cloned into new/, every name inside the registry's 16-byte field
ok   it answers the unlock test for rows past the shipped forty test answered from Lua, both writers suppressed
ok   no name redirect fires on the index alone      393 and 804 are live rows (MSSL, weapon row 9), so both match on ctx.ra too
ok   the description ships as banks the mod owns    7 language(s), MES_450 untouched
ok   each id base gets its own entry with the right prompt hangar / shop / livery, prompt line preserved
ok   the new text is the text that was asked for    '[ XFA-27 ] A prototype built around a canard'
ok   every hook that needs the new row checks the table really has it 6 guarded
ok   the script picks the bank by language and the base by call site 5 call sites in sub_162CC
ok   every .MES on the disc parses and packs back byte for byte 623 bank(s), 45,801 entries
ok   an entry re-encodes byte for byte from its decoded lines 45,801 of 45,801
ok   the header's count is the line count           45,801 of 45,801 -- 0xFFF4 is an icon, not a break
ok   a text line's stored width recomputes from its characters 65,440 of 65,440 in 7 language(s)
ok   a line printed as source reads back as the same line 71,744 of 71,744
ok   the .MPD mixer poses the control surfaces      11 bone(s) move at full pitch, 8 of 8 rules live
ok   every aircraft on the disc loads               41 aircraft
ok   an out-of-range value names the field, not the struct format PL_PARAM.PRM row 11: bar_speed (+376, u8) cannot hold 999: the range is 0 .. 255
ok   a glTF and a PNG become game records that parse back PMD x4, ANM x2, PDW x16, MPD x1
ok   the skin overrides the glTF's own texture rather than racing it 16 .PDW record(s), written once each
ok   the generated Lua avoids the two formatting traps 3 script(s)
ok   the generated Lua compiles                     3 script(s) through luacheck.exe
ok   the window builds and every panel fills        7/7 rows, 7 tabs
ok   picking a clip and scrubbing poses the aircraft 4 clip(s), 11 bone(s) move at frame 50

36 checks, 0 failure(s)
```

### Ranges

Most of a 392-byte row is one-byte fields. The schema knows what each field
holds, so:

* the stats tree **clamps and says so** in the status bar rather than storing
  it and failing later;
* every spin box in the Loadout tab takes its range from the schema, so
  changing a field from `u8` to `u16` moves the widget with it;
* `Project.set_stat` refuses out of range at the point of the mistake, or
  clamps with `clamp=True` and returns what it stored;
* and underneath all of it `acx_fmt`'s writer names the record, the row, the
  field, its offset, its type and the legal range — so `acxfmt.py apply` says

  ```
  error: PL_PARAM.PRM row 11: bar_speed (+376, u8) cannot hold 999: the range is 0 .. 255
  ```

  where it used to say `struct.error: 'B' format requires 0 <= number <= 255`,
  which names neither the field nor the row.

### The rest

Three of those carry most of the weight. The envelope gate solves
`Aircraft_SpeedEnvelope`'s own arithmetic and checks the answer against figures
`PRM.md` derives independently. The scan gate reimplements
`Aircraft_RowForHangarSlot` and asks it to find the new row, which decides
whether a forty-first aircraft appears at all. The Lua gate compiles what the
tool wrote, since a script that does not parse is a mod that does nothing.
Build the checker with

```
gcc -O1 -w -Ithird_party/lua -o build/luacheck.exe luacheck.c third_party/lua/*.c
```

and the selftest finds it in `build/`.
