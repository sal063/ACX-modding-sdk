# Tables

A family of the game's formats has one shape: a `u32` count followed by rows of
a fixed stride. Each is described once in `acx_fmt/schemas/*.toml`, and both the
Python tools and the in-game editor are generated from that description.

```
python acxfmt.py list
python acxfmt.py check <game>
```

`check` validates every schema against every copy on the disc. All 13 pass:

| record | rows × stride | what | edits take effect |
|---|---|---|---|
| `PL_PARAM.PRM` | 42 × 392 | aircraft, [fully described](aircraft.md) | on copy |
| `WPN_PRM.PRM` | 100 × 44 | weapons | in place |
| `GUN_PRM.PRM` | 10 × 8 | guns | in place |
| `WND_PRM.PRM` | 200 × 28 | menu windows | on reopen |
| `WND_ITEM.PRM` | 744 × 20 | menu buttons | in place |
| `WND_BG.PRM` | 144 × 12 | window frames | in place |
| `MMES_*.PRM` | 1243 × 32 | every menu label | in place |
| `CONT.PRM` | 354 × 32 | unit display names | in place |
| `MODEL.PRM` | 135 × 8 | model container names | in place |
| `TGT.PMT` | 10 × 32 | mission targets | on reopen |
| `OBJ.OMD` | 12 sections | mission placements and routes | on load |
| `MIS.OMD` | 51 sections | objectives, triggers, actions | on load |
| `NPCOBJ.OMD` | 11 sections | the global unit catalogue | on load |

Every byte of a `PL_PARAM`, `WND_PRM`, `WND_ITEM`, `WND_BG` and `MMES` row is
accounted for. The three `.OMD` families are covered in
[formats.md](formats.md).

## The in-game editor

`pspreco-sdl3.exe` has a live editor for these tables. **F4** is the graphics
menu; **F5** is the tables. Pick one along the top.

* Every float in a table's leading block gets a control, not only the ones with
  a known meaning.
* Colour says how much is known: **green** a traced reader, **amber** inferred
  from which upgrade part modifies the field, **grey** nothing. Hover for the
  evidence. The second is never presented as the first.
* Speeds show in km/h beside the raw value.
* The **stock** column shows what the disc shipped, highlighted where it has
  been changed. *Revert this row* puts it back.
* **Save as mod** writes the table to `mods/<name>/assets/` — an ordinary
  drop-in replacement, no different from one made by hand.

Labels get a filtered list rather than a row picker, since there are 1243 of
them.

## How an edit reaches the running game

Three cases, and the editor labels which one a table is.

**In place.** The engine indexes the table directly, so a write is live. Weapons
(`Wpn_CacheParamTables` keeps `Res_GetByName("WPN_PRM.PRM") + 4` in a global),
guns (`8 * gun_type + base`, computed on demand), buttons and labels.

Labels are the most immediate: `MMES_String` recomputes `base + 4 + 32 * index`
on every draw, so retyping a label changes the menu as you type.

**On reopen.** `WND_PRM` is copied into a 36-byte block when a window is *built*
(`sub_12E598`), so an edit lands the next time that window opens.

**On copy.** `PL_PARAM` is the only one. `Aircraft_Load` does:

```c
sub_215DB8(a2 + 600, 392 * a3 + PL_PARAM + 4, 392);   // row -> object
*(a2 + 992) = a2 + 600;
sub_678A0(a1, a2, *(a2 + 992));                       // parts, in place
```

The flight model the engine integrates is a copy at `object+600` with the fitted
upgrade parts already folded in, and the table itself is read once at spawn. So
the editor writes both, which is why an aircraft changes while you are flying
it.

Two consequences:

* Editing a field overwrites the part bonus **for that field only**, until the
  next spawn. The rest of the row keeps its bonuses.
* Rows **40 and 41 are not aircraft**. They are the ceiling and floor the parts
  pass clamps against. The editor says so when they are selected.

The live half needs the hook dispatch, which the default build has;
`Aircraft_Load` has three direct call sites and one indirect. Under
`--no-moddable` the table still edits and applies on the next spawn.

## The speed unit is 43.2 km/h

One value per unit, confirmed three ways against the table's own constants:

| field | raw | × 43.2 | independently documented as |
|---|---|---|---|
| `+32` | 13.8889 | 600.0 km/h | exactly 600 on all 42 rows |
| `+44` | 1.1574 | 50.0 km/h | exactly 50 on all 42 rows |
| row 0 `+8` | 97.75 | 4222.8 km/h | Fenrir, 4223 km/h |

`docs/moddability.md` in the recompilation repo reads 13.889 as "50 km/h
expressed in m/s". That is numerically true of that one value, but it cannot
also make `+44` fifty, so the factor is 43.2 and not 3.6. One world unit is
0.2 m by the same method, from the speed integrator's gravity term.

## Editing from the command line

```
python acxfmt.py show  <game> PL_PARAM.PRM --row 11 --notes
python acxfmt.py dump  <game> WPN_PRM.PRM  out.json
python acxfmt.py apply <game> WPN_PRM.PRM  edited.json mods/mine/assets/
python acxfmt.py diff  <game> PL_PARAM.PRM mods/mine/assets/PL_PARAM.PRM
```

`apply` starts from the original payload and overwrites only the fields named in
the JSON, so undescribed bytes survive. That matters: `WPN_PRM` has fifteen
untraced bytes a row, `WND_ITEM` has eight bytes of runtime scratch, and every
table carries eight bytes of slack past its last row.

An out-of-range value names the field rather than failing inside `struct`:

```
PL_PARAM.PRM row 11: bar_speed (+376, u8) cannot hold 999: the range is 0 .. 255
```

To add a field or a whole table, see [formats.md](formats.md).
