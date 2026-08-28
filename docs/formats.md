# Formats and missions

A family of the game's formats has one shape: a `u32` count followed by rows of
a fixed stride. `PRM.md` in the recompilation repo lists about twenty. Rather
than a tool per table, each is described once in `acx_fmt/schemas/*.toml` and
everything else is generated from that description.

For the table family itself and the in-game editor, see
[tables.md](tables.md). This page covers the mission formats and how to
describe a new format.

```
python acxfmt.py list
python acxfmt.py check  <game>                       every schema against the disc
python acxfmt.py show   <game> PL_PARAM.PRM --row 11 --notes
python acxfmt.py dump   <game> WPN_PRM.PRM  out.json
python acxfmt.py apply  <game> WPN_PRM.PRM  edited.json  mods/mine/assets/
python acxfmt.py diff   <game> PL_PARAM.PRM mods/mine/assets/PL_PARAM.PRM
python acxfmt.py grow   <game> WND_PRM.PRM 56 mods/mine/assets/ --clone 2
python acxfmt.py gen-c  <repo>                       regenerate the runtime tables
```

Two shapes are supported. `kind = "table"` is the count-plus-fixed-stride
family; `kind = "sections"` is the OMD family, where a header of
`(count, offset)` pairs describes variable sections and the strides are
*derived* rather than declared.

Described so far, 10 tables and 3 section tables:

| record | rows × stride | what | live |
|---|---|---|---|
| `PL_PARAM.PRM` | 42 × 392 | aircraft, 100% described, see [aircraft.md](aircraft.md) | copy |
| `WPN_PRM.PRM` | 100 × 44 | weapons | in place |
| `GUN_PRM.PRM` | 10 × 8 | guns | in place |
| `WND_PRM.PRM` | 200 × 28 | menu windows | on reopen |
| `WND_ITEM.PRM` | 744 × 20 | menu buttons | in place |
| `WND_BG.PRM` | 144 × 12 | window frames | in place |
| `MMES_*.PRM` | 1243 × 32 | every menu label | in place |
| `OBJ.OMD` | 12 sections | mission placements, routes | on load |
| `MIS.OMD` | 51 sections | objectives, triggers, actions | on load |
| `NPCOBJ.OMD` | 11 sections | the global unit catalogue | on load |
| `CONT.PRM` | 354 × 32 | unit display names | in place |
| `MODEL.PRM` | 135 × 8 | model container names | in place |
| `TGT.PMT` | 10 × 32 | mission targets and runways | on reopen |

The menu four are fully described — every byte of a `WND_PRM`, `WND_ITEM`,
`WND_BG` and `MMES` row is accounted for.

## Section tables — the OMD family

```
+0x00  u16      a header marker
+0x02  u16      a second marker
+0x04  ...      N pairs of (u16 count, u16 offset)   -- offset in 32-bit WORDS
```

`N` is not stored: the first pair's byte offset *is* where the header ends, so
`N = pairs[0].offset - 1`. A section runs from its own offset to the next
one's, and **its stride is that span divided by its count** — not declared
anywhere. `OMD.md` makes the point that the derivation is what makes the model
trustworthy, and the reader checks it on every run:

```
ok   MIS.OMD      65 copies, 12047 records, strides all consistent; 45 of 51 sections described
ok   NPCOBJ.OMD    1 copies,   678 records, strides all consistent; 11 of 11 sections described
ok   OBJ.OMD      65 copies,  9283 records, strides all consistent; 12 of 12 sections described
```

Two things that bite:

- **The last populated section has no next offset**, and the payload past it
  carries the record builder's padding — 4, 8 or 12 bytes in the files here.
  Dividing the span by the count there gives a wrong stride, so the schema's
  declared stride wins for that one section and only an undeclared last
  section falls back to dividing.
- **`NAME####.OMD` is not a section table.** 48 of the 181 `.OMD` records are
  ASCII debug name lists that happen to share the extension.

Nine sections across the two mission formats are described, and every one
round-trips byte-exact across every file on the disc:

```
round-trips: 840 ok, 0 failed  (every schema, every copy on the disc)
   MIS.OMD  section  0 settings          65 records
   MIS.OMD  section  2 clear_phase0      66 records
   MIS.OMD  section  3 clear_phase2      65 records
   MIS.OMD  section  4 fail_phase0       95 records
   MIS.OMD  section  5 fail_phase2       73 records
   MIS.OMD  section 46 trig_destroyed   554 records
   OBJ.OMD  section  0 placement       2818 records
   OBJ.OMD  section 10 route_node      2409 records
   OBJ.OMD  section 11 route           1039 records
```

Every section of `OBJ.OMD` and `NPCOBJ.OMD` is described, and 45 of `MIS.OMD`'s
51: its settings, all four condition sections, all 12 trigger tables, and the
parameter records of every action opcode the shipped missions use.

```
round-trips: 1475 ok, 0 failed   (32,014 records)
```

## The mission script

`sub_15D6D4` is a 33-case switch: action opcode *k* reads section `12 + k` at
`base + stride * param`. Both the stride and every field offset in the schema
are that function's own arithmetic, and each trigger layout came out of its own
handler. They differ more than the docs suggest — section 45's action slot is
at `+5/+6`, section 47's at `+6/+7`, and the if/else kinds put two slots at the
end.

Two corrections to `mission-data.md` fell out: the at-frame
trigger's threshold is an **s16 at +8**, not a u32; and its action slot is at
`+5/+6`, not at the end of the record.

Sixteen opcodes are handed to their handler by pointer rather than unpacked by
the dispatcher, so their fields came from the handlers. What they turned out to
be:

| opcode | what it does |
|---|---|
| `0x01` | play a **list** of radio lines — up to 16 ids, `0xFF`-terminated |
| `0x02` | play a **range** of radio lines, first..last |
| `0x14` / `0x15` | set / clear a mask in the object's state at `obj+212` — the same word trigger 51 tests |
| `0x16` | **branch** on that state into two nested `(opcode, param)` slots |
| `0x18` | add to the object's value at `obj+210` — the field trigger 54 tests — clamped to ±30000 |
| `0x19` / `0x1A` | set / clear bit `0x1000` at `obj+140` |
| `0x1D` | **re-arm up to four triggers** — four `(section, index, group)` triples, sentinel 12 |
| `0x1E` | re-arm one, conditional on two comparisons |
| `0x20` | presentation variant: −1 clears state bits 16/17, 0 sets 16, 1 sets 17 |

`sub_160714` takes `(section, index, group)` where section 0..11 selects
trigger section 45..56 — so a script can put a fired trigger back on the board,
and the byte at `+4` does double duty as the phase and as the handle it is
re-armed by.

The consistency check puts three independently decoded structures against each
other. Every action reference, including those nested inside `0x11` compares
and `0x16` branches, must name a real record, and every re-arm must name a real
trigger section:

```
5268 top-level action references
1081 nested references (inside 0x11 compares and 0x16 branches)
 295 re-arm targets
1368 "do nothing" sentinels
   0 inconsistent
```

A wrong field offset anywhere puts an opcode outside 0..32 or an index past the
end of a section. None appear, across all 65 missions.

Sections 51, 52 and 53 — the object-state triggers — hold **zero records
across all 65 missions**. The engine polls them; the shipped game never uses
them.

```
python acxfmt.py script <game> MS00_00

  trig_at_frame  (10)
    [  0] when at frame 60 (2.0s)    then counter 7 += 1
    [  1] when at frame 30 (1.0s)    then re-arm trigger section 45 group 0
    [  3] when at frame 150 (5.0s)   then radio lines 0..5
  trig_destroyed  (4)
    [  0] when object 9 is destroyed then counter 4 += 1
```

## Resolving a placement

The chain `sub_162EF4` walks at mission load, and the reason a type row copied
out of one mission means the same unit in another:

```
placement (class, variant)
  -> OBJ.OMD  section `class`, row `variant`, byte 0
  -> NPCOBJ.OMD section `class`, that record, s16 at +0
  -> NPCOBJ.OMD section 0:  u16 +0 -> CONT.PRM name
                            u8  +2 -> MODEL.PRM container
```

```
python acxfmt.py units <game> --mission MS00_09 --list

    2  F-16C    OTHR05 + OT05C0..C3   class 1
   61  E-767    FLY06                 class 1
   65  B-2A     FLY08                 class 1
```

A model index of 40 or more means the name *is* the container; below 40 it is
a player-class fighter sharing `OTHR%02d` with four colour variants picked
from the placement's side byte; 255 means no model at all — the mission cores,
trigger volumes and the hit boxes around large units.

Four spot checks against figures the docs derive separately: `MODEL.PRM[129]`
is `SPE00` (the Gleipnir), `CONT.PRM[281]` is `F-22`, `CONT.PRM[36]` is
`F-4E`, and exactly five section-0 records point at `SPE00` — all reading
`GLEIPNIR`. **372 placements do not resolve, and every one is class 0**, which
is the documented behaviour: the player's own aircraft has no type table
because the airframe is chosen in the hangar.

### Two counts that disagree with the docs

Both are stated rather than reconciled, since the chain checks out four other
ways:

- `mission-data.md` says **3,916 placements** on the disc; the parser measures
  **3,836** across the 65 files that document names.
- It says **642 type rows collapse to 101 distinct placeable units**; the
  parser sees 1,188 type rows. Its breakdown (50 aircraft, 15 ship, 13 ground,
  5 structure, rest markers) is a *model-container* count, and by that measure
  the parser gets 104 among placed units — close, but not the same method. So
  `units` reports all three honest answers: catalogue entries, display names,
  and model containers.

Three of those numbers are independent checks rather than outputs. The 554
kill-trigger records and the 299 condition records (66+65+95+73) are exactly
the counts `mission-data.md` derives separately, and sides across all 3,836
placements are only ever 0, 1 or 2, which is what makes `+0x02` a side rather
than a general group number.

## Reading and growing a mission

```
python acxfmt.py mission <game> MS00_09
```

prints the whole thing: the time limit, the out-of-bounds box computed the way
`sub_157664` computes it, the clear and fail conditions written out as "you win
when" / "you lose if", placements by side, routes, and the trigger script by
kind.

Authoring needs records to be *added*, and adding one moves every later
section — so that is a separate operation from editing:

```
python acxfmt.py grow-section <game> MS00_00 OBJ.OMD 0 2 out/ --clone 2
    section 0 32 -> 34 records, 3,948 -> 4,036 bytes, cloned from record 2
```

The whole header offset list is recomputed. Offsets are stored in 32-bit
words, so every section has to start on a 4-byte boundary; every stride in the
OMD family is a multiple of 4 (44 and 64 included) and the header is `4 + 4N`,
so that holds by construction and is asserted anyway.

## One source of truth

`gen-c` emits `generated/acx_tables.c`, which the in-game editor reads for its
field names, notes, units and colour tiers. A field is therefore described in
exactly one place:

```
acxfmt/schemas/PL_PARAM.toml
        |
        +--> Python: read, write, JSON, diff, validate
        +--> C:      generated/acx_tables.c  ->  the F5 editor
```

Add a field to the TOML, run `gen-c`, rebuild.

## Two rules the codec enforces

**Writing preserves undescribed bytes.** No schema describes every byte, and
the gaps are real: `WPN_PRM` has fifteen untraced bytes a row, `WND_ITEM` has
eight bytes of runtime scratch, and every table carries 8 bytes of slack past
its last row. `apply` starts from the original payload and overwrites only
described fields, so all seven round-trip byte-identical:

```
ok   PL_PARAM.PRM   ok   WPN_PRM.PRM   ok   GUN_PRM.PRM   ok   WND_PRM.PRM
ok   WND_ITEM.PRM   ok   WND_BG.PRM    ok   MMES_EN.PRM
```

That also means `diff` reports only what it can name. The spike mod's
`WPN_PRM.PRM` shows `0 described field(s) differ`, correctly — its only change
is a marker written into the slack.

**`traced` is a claim.** It means a reader was found in the binary, as opposed
to a meaning inferred from which upgrade part modifies the field. The loader
rejects a field marked `traced` with no note, because the editor colours by it
and an optimistic flag turns a guess into a claim.

## Growing a table

Nothing in the engine bounds-checks these counts, which is what makes a new
menu possible at all. `WND_PRM` ships 200 rows and the config object keeps one
cursor byte per window id with its next field at `cfg+256`, so ids 200–255 are
free:

```
python acxfmt.py grow <game> WND_PRM.PRM 56 mods/mine/assets/ --clone 2
    200 -> 256 rows, 5,612 -> 7,180 bytes, cloned from row 2
```

`--clone` matters: a zeroed `WND_PRM` row is a window with no items and no
style, not a blank one, so starting from a working window is usually right.
The record simply gets bigger — the mod loader places any-size records in the
mod heap, so nothing needs repacking.

`apply` deliberately refuses to grow. Changing values and changing the shape
of a table are different operations and conflating them is how a mod ends up
with a count that does not match its rows.

## What `check` tells you

```
ok   GUN_PRM.PRM    10 rows x 8   =    84 of    92 B, slack 8   1 named,  0 traced, 100% described
ok   MMES_EN.PRM  1243 rows x 32  = 39780 of 39788 B, slack 8   1 named,  1 traced, 100% described
ok   PL_PARAM.PRM   42 rows x 392 = 16468 of 16476 B, slack 8 110 named,100 traced, 100% described
ok   WND_BG.PRM    144 rows x 12  =  1732 of  1740 B, slack 8   2 named,  2 traced, 100% described
ok   WND_ITEM.PRM  744 rows x 20  = 14884 of 14892 B, slack 8   4 named,  4 traced, 100% described
ok   WND_PRM.PRM   200 rows x 28  =  5604 of  5612 B, slack 8  12 named, 12 traced, 100% described
ok   WPN_PRM.PRM   100 rows x 44  =  4404 of  4412 B, slack 8   3 named,  5 traced, 100% described
```

Every one of the seven carries exactly 8 bytes of slack, which is the record
builder padding `4 + payload` to a multiple of 16.

`coverage` is how much of a row the schema accounts for. PL_PARAM reads 100%
because the flight model was traced back to the functions that read it; see
[aircraft.md](aircraft.md). Sixteen of its floats are described as having no
reader anywhere, and are marked `traced = false` accordingly.

## Writing a schema

```toml
record = "GUN_PRM.PRM"
title  = "Guns"
region = "MAIN.bin"     # which .bin holds it, when the name is ambiguous
stride = 8
header  = 4             # bytes before row 0 -- the count word
float_block = 0         # leading floats the editor enumerates slot by slot
live = "inplace"        # "copy": engine copies a row out at spawn (PL_PARAM)
                        # "reopen": copied when a window is built (WND_PRM)
# aliases = [...]       # one field list over a family, e.g. MMES per language
# list_view = true      # render every row down the page, not a row picker
live_note = "sub_1A672C computes 8 * gun_type + base on demand."

[[field]]
off = 1
type = "u8"             # f32 u8 s8 u16 s16 u32 s32 str
# len = 32              # str only: the fixed cell width, NUL-padded
name = "power?"         # a trailing ? is the convention for an inference
note = "48,32,24,16,16,16,32,8,72,24 -- the only byte with real spread"
traced = false
scale = 43.2            # optional: show `value * scale` beside the raw number
unit  = "km/h"
```

Units in this game are not SI. One speed unit is 43.2 km/h and one world unit
is 0.2 m, both measured rather than assumed; the derivation is in
[tables.md](tables.md).

## Regenerating

`recomp/emit/emit_c.py` clears `generated/`, so after re-emitting the
recompiled C, put the generated pieces back:

```
python acxsdk.py gen ../Ace-Combat-X-Recompilation   # acx_symbols.h, acx_symtab.c
python acxfmt.py gen-c ../Ace-Combat-X-Recompilation # acx_tables.c
```

## Not covered

Two shapes are handled: count-plus-fixed-stride, and the OMD section table.

Outside it: `PMD` (models), `PDW` (textures) and the terrain formats, each of
which has its own shape. `PMD` and `PDW` have readers in
`docs/tools/acxmodel`; `MES` and `TTL` are handled by `acx_mes`, see
[text.md](text.md).

Within the mission formats, still undescribed:

- **Six of `MIS.OMD`'s sections** — 6 through 11. They hold no records in any
  shipped mission.
- **Four action opcodes with no references anywhere** — 0x03, 0x17, 0x1C and
  0x1F. Their strides are asserted and their handlers named, but no shipped
  mission uses them, so there is nothing to check a decode against.
- **Three opcodes decoded only as far as their arguments** — 0x00 (445
  references), 0x10 and 0x13. The dispatcher unpacks their bytes but the
  handlers were not followed.
