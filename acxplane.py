#!/usr/bin/env python3
"""acxplane.py -- the aircraft workbench.

    python acxplane.py <game>                       the GUI
    python acxplane.py <game> --fig 2               open on the F-22
    python acxplane.py <game> --selftest            no display needed

    python acxplane.py <game> show    11            one row, decoded
    python acxplane.py <game> envelope 2            top and stall speed by altitude
    python acxplane.py <game> loadout 11            the five slots, resolved
    python acxplane.py <game> surfaces 2            what the .MPD mixer drives
    python acxplane.py <game> newslot  --name XFA-27 --out mods/
    python acxplane.py <game> probe    --out probe.lua

Everything the GUI can do, this package can do headlessly; the GUI is the shell
and `acx_plane/` is the tool.  See modding_tools/MODDING.md for what a mod
folder means and FORMATS.md for where the field descriptions come from.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from acx_plane import build as build_mod                       # noqa: E402
from acx_plane import lua as lua_mod                           # noqa: E402
from acx_plane import stats as stats_mod                       # noqa: E402
from acx_plane.catalog import (CEILING_ROW, FLOOR_ROW, WEAPON_EMPTY,  # noqa: E402
                               Catalog)
from acx_plane.paths import default_game, repo_root            # noqa: E402
from acx_plane.project import NEW_SLOT, REPLACE, Project       # noqa: E402


def _game(a):
    g = a.game or default_game()
    if not g:
        raise SystemExit("no game tree given and none found nearby; run "
                         "tools/isoextract.py then tools/cdiextract.py")
    return g


# ---------------------------------------------------------------------------
# the GUI
# ---------------------------------------------------------------------------

def run_gui(game, fig: int, lang: str, shot: str | None = None,
            pitch: float | None = None) -> int:
    from PySide6 import QtCore, QtWidgets
    from acx_plane.ui import Window
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    w = Window(game, fig, lang)
    w.resize(1500, 940)
    w.show()
    if not shot:
        return app.exec()
    # A rendered frame is the only real evidence the viewport works, and
    # it has to come from a real context -- offscreen Qt still builds the
    # widget tree but never links a shader.
    if pitch is not None:
        w.sliders[1].setValue(int(pitch))
    holder = {}

    def grab():
        app.processEvents()
        w.view.makeCurrent()
        w.view.paintGL()
        holder["img"] = w.view.grabFramebuffer()
        w.view.doneCurrent()
        holder["img"].save(shot)
        w.grab().save(shot.replace(".png", "-window.png"))
        app.quit()

    QtCore.QTimer.singleShot(900, grab)
    app.exec()
    print(f"wrote {shot} and {shot.replace('.png', '-window.png')}")
    return 0


# ---------------------------------------------------------------------------
# headless commands
# ---------------------------------------------------------------------------

def cmd_show(a) -> int:
    c = Catalog.open(_game(a), a.lang)
    rows = c.aircraft_rows()
    fig = a.row
    row = rows[fig]
    short, long = c.short_name(fig), c.long_name(fig)
    print(f"FIG{fig:02d}  {short}   {long}")
    if fig in (CEILING_ROW, FLOOR_ROW):
        print("  (not an aircraft: the parts "
              + ("ceiling" if fig == CEILING_ROW else "floor") + ")")
    for line in stats_mod.Flight(row).summary():
        print("  " + line)
    print()
    for group, fs in stats_mod.grouped():
        if a.group and a.group.lower() not in group.lower():
            continue
        print(f"--- {group}")
        for f in fs:
            v = row[f.label]
            real = f"  = {f.display(v)}" if f.scale else ""
            tier = {"traced": "traced", "inferred": "inferred",
                    "unknown": "-"}[f.tier]
            clamp = stats_mod.clamp_range(rows, f)
            cl = f"   [{clamp[0]:.6g} .. {clamp[1]:.6g}]" if clamp else ""
            print(f"  +{f.off:<4} {f.type:<4} {f.label:<24} {v!r:>14}{real}"
                  f"   [{tier}]{cl}")
            if a.notes and f.note:
                print(f"        {f.note}")
    return 0


def cmd_envelope(a) -> int:
    c = Catalog.open(_game(a), a.lang)
    row = c.aircraft_rows()[a.row]
    fl = stats_mod.Flight(row)
    print(f"FIG{a.row:02d} {c.short_name(a.row)}")
    print(f"{'altitude':>10} {'top':>10} {'stall':>10} {'settle':>10} "
          f"{'sink':>8} {'roll':>8} {'pitch':>8}")
    ceiling = max(fl.ceiling_m(), 1000.0)
    for i in range(11):
        alt_m = ceiling * i / 10.0
        vmax, vmin, vset = fl.envelope_kmh(alt_m)
        alt_u = alt_m / stats_mod.METRES_PER_UNIT
        sink = fl.sink_rate(vmin / stats_mod.KMH_PER_UNIT, alt_u)
        rates = fl.axis_rates(vmax / stats_mod.KMH_PER_UNIT, alt_u)
        print(f"{alt_m:10,.0f} {vmax:10,.0f} {vmin:10,.0f} {vset:10,.0f} "
              f"{sink:8.3f} {rates['roll']:8.0f} {rates['pitch']:8.0f}")
    print("\naltitude in metres, speeds in km/h, sink in world units per "
          "frame at the stall, rates in degrees per second at full stick")
    return 0


def cmd_loadout(a) -> int:
    c = Catalog.open(_game(a), a.lang)
    p = Project(c, REPLACE, a.row)
    row = p.row(a.row)
    print(f"FIG{a.row:02d} {c.short_name(a.row)}")
    print(f"  gun          GUN_PRM row {row['gun_type']}, "
          f"{row['gun_rounds']} rounds, muzzle preset {row['gun_mount']}"
          + ("  (twin cannon)" if row['gun_mount'] in (7, 8) else ""))
    print(f"  missiles     {row['missile_ammo']}")
    print(f"  bars         " + "  ".join(
        f"{n}={row[l]}" for n, l in zip(
            c.bar_names(),
            ("bar_speed", "bar_air_to_air", "bar_air_to_ground",
             "bar_mobility", "bar_stability", "bar_defense"))))
    for s in p.loadout(a.row):
        if s["weapon"] == WEAPON_EMPTY:
            print(f"  slot {s['slot']}       (empty)")
            continue
        print(f"  slot {s['slot']}       {s['weapon']:3d} {s['name']:<8} "
              f"{s['rounds']:3d} rounds   a2a {s['air_to_air']:3d}  "
              f"a2g {s['air_to_ground']:3d}   {s['price']:,} cr")
        print(f"               lock-on cone "
              f"{(row['bar_air_to_air'] + s['air_to_air']) / 20.0:.2f} deg "
              f"air, {(row['bar_air_to_ground'] + s['air_to_ground']) / 20.0:.2f}"
              f" deg ground   (Aircraft_LockOn)")
        print(f"               rails WEP{s['weapon']:02d}_00..")
    return 0


def cmd_surfaces(a) -> int:
    from acx_plane.glview import Mixer
    from acx_plane.paths import ensure_acxmodel
    ensure_acxmodel()
    from acxmodel import Archive, scene
    ar = Archive(_game(a), stock=True)
    craft = scene.load_aircraft(ar, a.row, a.lod)
    mx = Mixer(craft.model)
    if mx.blend is None:
        print(f"FIG{a.row:02d} has no .MPD control-surface table")
        return 1
    if a.pitch is not None:
        mx.inputs[1] = a.pitch
    if a.roll is not None:
        mx.inputs[3] = a.roll
    if a.yaw is not None:
        mx.inputs[2] = a.yaw
    if a.speed is not None:
        mx.inputs[6] = a.speed
    rows = mx.report()
    print(f"FIG{a.row:02d}{a.lod}  {len(rows)} mixer rules, inputs "
          f"pitch={mx.inputs[1]:g} yaw={mx.inputs[2]:g} roll={mx.inputs[3]:g} "
          f"speed={mx.inputs[6]:g}")
    print(f"  {'slot':>4} {'bones':<24} {'driven by':<18} {'value':>7} "
          f"{'verts':>6}  state")
    for r in rows:
        state = ("moves" if r["moves"]
                 else ("no bone of that name" if not r["bones"]
                       else "nothing is skinned to it"))
        print(f"  {r['slot']:>4} {', '.join(r['bones'])[:24]:<24} "
              f"{', '.join(r['inputs'])[:18]:<18} {r['value']:7.3f} "
              f"{r['verts']:6d}  {state}")
    print(f"\n{sum(1 for r in rows if r['moves'])} of {len(rows)} will "
          f"visibly move something")
    return 0


def cmd_newslot(a) -> int:
    c = Catalog.open(_game(a), a.lang)
    p = Project(c, NEW_SLOT, a.row)
    p.name = a.mod or (a.name or "new-aircraft").lower().replace(" ", "-")
    p.donor = a.donor
    p.art_slot = a.art
    if a.name:
        p.set_name(a.row, short=a.name, long=f"{a.name} /Fighter")
    if a.price is not None:
        p.set_stat(a.row, "price", a.price)
    for line in p.report():
        print("  " + line)
    out = build_mod.build(p)
    print()
    print("\n".join(out.summary()))
    if a.out:
        path = build_mod.write_mod(out, a.out, p.name)
        print(f"\nwrote {path}")
    return 0


def cmd_probe(a) -> int:
    offsets = [f.off for f in stats_mod.fields()
               if f.is_float and f.off < 288 and not f.traced]
    text = lua_mod.emit_stat_probe(offsets, "probe")
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print(f"wrote {a.out}: watches {len(offsets)} untraced float(s)")
    else:
        print(text)
    return 0


def cmd_fields(a) -> int:
    """The decode, as a table -- what has a reader and what does not."""
    traced = named = 0
    for group, fs in stats_mod.grouped():
        print(f"--- {group}")
        for f in fs:
            traced += f.traced
            named += bool(f.name)
            print(f"  +{f.off:<4} {f.type:<4} {f.label:<24} "
                  f"{f.tier:<9} {f.unit or '':<5} {f.note[:70]}")
    total = len(stats_mod.fields())
    print(f"\n{total} fields, {named} named, {traced} with a traced reader")
    return 0


# ---------------------------------------------------------------------------
# selftest
# ---------------------------------------------------------------------------

def selftest(game, deep: bool = False) -> int:
    """Every capability, headless.  Gates print ok/FAIL with counts."""
    import os
    from acx_fmt import schema
    from acx_plane.glview import Mixer
    from acx_plane.paths import ensure_acxmodel
    ensure_acxmodel()
    from acxmodel import Archive, scene

    fails = checks = 0

    def gate(name, ok, detail=""):
        nonlocal fails, checks
        checks += 1
        if not ok:
            fails += 1
        print(f"{'ok  ' if ok else 'FAIL'} {name:<46} {detail}")

    c = Catalog.open(game)
    t = schema.get("PL_PARAM.PRM")

    # G1 -- the schema describes every byte and round-trips
    v = t.validate(c.pl_param)
    gate("PL_PARAM schema covers the whole row",
         v["coverage"] >= 0.999,
         f"{100 * v['coverage']:.0f}% of {t.stride} bytes, "
         f"{v['named']} named, {v['traced']} traced")
    gate("PL_PARAM round-trips byte for byte",
         t.from_json(c.pl_param, t.to_json(c.pl_param)) == c.pl_param,
         f"{v['rows']} rows")

    # G2 -- the engine arithmetic against figures derived elsewhere
    f22 = stats_mod.Flight(c.aircraft_rows()[2])
    sea = f22.envelope_kmh(0.0)[0]
    high = f22.envelope_kmh(8500.0)[0]
    gate("speed envelope matches the documented F-22 figures",
         abs(sea - 1582) < 3 and abs(high - 3064) < 4,
         f"{sea:,.0f} km/h sea level, {high:,.0f} km/h at 8.5 km")
    fen = stats_mod.Flight(c.aircraft_rows()[0])
    peak = fen._g("vmax_at_best_alt") * stats_mod.KMH_PER_UNIT
    gate("the Fenrir still tops out at 4,223 km/h", abs(peak - 4223) < 2,
         f"{peak:,.0f} km/h")
    rates = f22.axis_rates()
    gate("roll is the fastest axis and yaw the slowest",
         rates["roll"] > rates["pitch"] > rates["yaw"],
         f"roll {rates['roll']:.0f}, pitch {rates['pitch']:.0f}, "
         f"yaw {rates['yaw']:.0f} deg/s")

    # G3 -- the roster scan, reimplemented from sub_1C4E8
    order = c.hangar_order()
    gate("the hangar scan finds forty aircraft with no gaps",
         len(order) == 40 and [p for p, _r in order] == list(range(1, 41)),
         f"{len(order)} positions, sentinel at row {c.sentinel_row()}")

    # G4 -- names resolve through the three MMES bases
    gate("MMES bases resolve",
         c.short_name(2) == "F-22" and c.weapon_name(24) == "XMAA"
         and c.bar_names()[1].lower().startswith("air"),
         f"762+2={c.short_name(2)!r}  384+24={c.weapon_name(24)!r}  "
         f"470+1={c.bar_names()[1]!r}")

    # G5 -- a replacement mod builds and only touches what it should
    p = Project(c, REPLACE, 11)
    p.name = "selftest-replace"
    p.set_stat(11, "thrust", 0.09)
    p.set_name(11, short="TEST", long="TEST /Fighter")
    p.set_weapon(11, 3, row=24, rounds=30, air_to_air=40, air_to_ground=12,
                 price=5000)
    out = build_mod.build(p)
    diff = t.diff(c.pl_param, out.assets["PL_PARAM.PRM"])
    # thrust plus the five bytes of slot 3.  The count matters: writing
    # starts from the original payload and overwrites only described fields,
    # so the eight bytes of slack and every field nobody has decoded survive.
    gate("a stat mod changes exactly the fields it was given",
         len(diff) == 6 and all(r == 11 for r, _f, _a, _b in diff),
         f"{len(diff)} field(s), all on row 11")
    gate("it emits a script", "selftest-replace.lua" in out.scripts,
         f"{len(out.scripts['selftest-replace.lua'])} bytes of Lua")

    # G6 -- a new slot, and the scan reaching it
    p = Project(c, NEW_SLOT, 42)
    p.name = "selftest-slot"
    p.donor = 2
    p.set_name(42, short="XFA-27", long="XFA-27 /Fighter")
    p.description = ("[ XFA-27 ] A prototype built around a canard delta and\n"
                     "a thrust-vectoring core, fast and expensive.")
    out2 = build_mod.build(p)
    pl = out2.assets["PL_PARAM.PRM"]
    rows = t.read(pl)
    gate("the new table keeps the clamp rows where sub_678A0 looks",
         rows[CEILING_ROW]["price"] == 999999 and rows[FLOOR_ROW]["price"] == 100,
         f"{t.rows(pl)} rows, ceiling {rows[CEILING_ROW]['price']:,}")
    gate("the scan reaches the new row",
         _scan(t, pl, 40) == 42 and _scan(t, pl, 0) == 11,
         f"position 40 -> row {_scan(t, pl, 40)}")
    gate("the menu tables gained an entry",
         "WND_PRM.PRM" in out2.assets and "WND_ITEM.PRM" in out2.assets,
         ", ".join(sorted(out2.assets)))
    slot_lua = out2.scripts["selftest-slot.lua"]
    gate("the slot mod emits the runtime half",
         "Menu_BuildAircraftList" in slot_lua
         and "Aircraft_ApplyParts" in slot_lua,
         "roster + clamp hooks")
    # The unlock hooks are what actually let the cursor stop on the new entry:
    # Menu_LiveInput skips any item flagged 4, Menu_BuildAircraftList flags 4
    # anything the profile does not own, and unlockFlags is 40 entries with
    # fittedPart right after it -- so the writers have to be suppressed too or
    # owning a modded aircraft corrupts the fitted parts.
    body = slot_lua.partition("local function write_unlock")[2]
    suppressed = "return false" in body.partition("\nacx.hook(")[0]
    gate("it replaces the list cursor so entry 40 is reachable",
         "Menu_ListStep" in slot_lua and "LIST_STOCK" in slot_lua
         and "return false" in slot_lua.partition("Menu_ListStep")[2],
         "sub_12D474 is a fixed 2x20 grid; the script supplies N columns")
    gate("a new row gets its own FIG## asset set",
         len(out2.new) > 40 and any(k.startswith("FIG42") for k in out2.new)
         and all(len(k) < 16 for k in out2.new),
         f"{len(out2.new)} record(s) cloned into new/, every name inside the "
         f"registry's 16-byte field")
    gate("it answers the unlock test for rows past the shipped forty",
         all(s in slot_lua for s in ("Config_TestUnlock", "Config_SetUnlock",
                                     "Config_ClearUnlock")) and suppressed,
         "test answered from Lua, both writers suppressed")

    # G6a2 -- no redirect may be keyed on an MMES index alone.
    # 351 + 42 is 393, which is also 384 + 9 -- the weapon name MSSL. A remap
    # keyed on the number cannot tell the hangar's request from the weapons
    # panel's, and the aircraft's name appears in the loadout list. Same at
    # 762 + 42 = 804, "Host Competition". Every redirect must also match the
    # call site.
    import re as _re
    bad_remap = []
    for base, what in ((351, "long name"), (762, "short name")):
        for m in _re.finditer(r"^.*%d \+ M\.slot.*$" % base, slot_lua, _re.M):
            line = m.group(0)
            if "SITE" not in line and "--" not in line.split("+")[0]:
                # the guarded form reads `SITE[ctx.ra] and ctx.argN == base + M.slot`
                ctxwin = slot_lua[max(0, m.start() - 200):m.end()]
                if "_SITE[ctx.ra]" not in ctxwin:
                    bad_remap.append(f"{what}: {line.strip()[:60]}")
    collide = [(351 + p.fig, "MSSL, weapon row 9"),
               (762 + p.fig, "Host Competition")]
    gate("no name redirect fires on the index alone",
         not bad_remap,
         "; ".join(bad_remap[:2]) or
         "%d and %d are live rows (%s), so both match on ctx.ra too"
         % (collide[0][0], collide[1][0], collide[0][1]))

    # G6b -- the description, which cannot be written into MES_450
    from acx_mes import Bank, MesError
    from acx_mes.game import load_bank, LANG_ORDER
    from acx_mes.mes import _write_entry, _plain
    from acx_mes.width import text_width
    from acx_plane import description as desc_mod

    banks = {k: v for k, v in out2.new.items() if k.startswith("ACXD_")}
    gate("the description ships as banks the mod owns",
         len(banks) == len(LANG_ORDER)
         and "MES_450.MES" not in out2.assets and "MES_450.MES" not in out2.new,
         f"{len(banks)} language(s), MES_450 untouched")
    en = Bank.parse(banks["ACXD_EN.MES"], load_bank(game, "EN").font, "ACXD_EN")
    ids = sorted(desc_mod.OUR_IDS.values())
    gate("each id base gets its own entry with the right prompt",
         sorted(en.ids()) == ids
         and all(len(en.entries[i].lines) == 3 for i in ids)
         and "Cancel" in en.entries[8000].lines[-1].text
         and "Display" in en.entries[8002].lines[-1].text,
         "hangar / shop / livery, prompt line preserved")
    gate("the new text is the text that was asked for",
         en.entries[8000].lines[0].text.startswith("[ XFA-27 ]"),
         repr(en.entries[8000].lines[0].text[:44]))
    # Every hook that assumes row 42 exists has to check that it does. Another
    # mod replacing PL_PARAM.PRM wins the name and this one is dropped, which
    # leaves the menu tables claiming a row the table does not have.
    guarded, ungarded = 0, []
    for chunk in slot_lua.split("acx.hook")[1:]:
        head = chunk.split("function(ctx)", 1)
        if len(head) < 2:
            continue
        body = head[1][:220]
        name = head[0].strip(' _after("').split('"')[0]
        if name in ("Menu_BuildAircraftList", "Menu_ListStep",
                    "Config_TestUnlock", "Menu_ShowMesString",
                    "Aircraft_ApplyParts"):
            if "M.viable()" in body:
                guarded += 1
            else:
                ungarded.append(name)
    gate("every hook that needs the new row checks the table really has it",
         guarded >= 5 and not ungarded,
         f"{guarded} guarded" if not ungarded
         else "unguarded: " + ", ".join(sorted(set(ungarded))))

    gate("the script picks the bank by language and the base by call site",
         'acx.call("Config_Language"' in slot_lua
         and "SITE[ctx.ra]" in slot_lua
         and '[1] = "acxd_en.mes"' in slot_lua,
         f"{len(desc_mod.CALL_SITES)} call sites in sub_162CC")

    # G6c -- the format itself, against every bank on the disc
    from acx_rec import record
    from acx_mes.ttl import Font, FONT_REGIONS
    _by_dir = {v: k for k, v in FONT_REGIONS.items()}

    def _lang_of(rel):
        if rel in _by_dir:
            return _by_dir[rel]
        base = rel.rsplit("/", 1)[-1].upper()
        for code in LANG_ORDER:
            if code in base:
                return code
        return "EN"

    regions, fonts = {}, {}
    for rel, r in record.iter_records(game):
        n = r.name.upper()
        if n.endswith(".MES") or n.endswith(".TTL"):
            regions.setdefault(rel, {})[n] = r.payload()
    for rel, recs in regions.items():
        for n, blob in recs.items():
            if n.endswith(".TTL"):
                fonts[_lang_of(rel)] = Font.parse(blob, rel)
    nbank = npack = nent = nre = ndec = 0
    wok = wtot = 0
    parse_fail = []
    for rel, recs in sorted(regions.items()):
        lang = _lang_of(rel)
        font = fonts[lang]
        for n, blob in sorted(recs.items()):
            if not n.endswith(".MES"):
                continue
            nbank += 1
            try:
                b = Bank.parse(blob, font, f"{rel}:{n}")
            except MesError as e:
                parse_fail.append(str(e))
                continue
            npack += b.pack() == blob
            for e in b.entries.values():
                nent += 1
                nre += _write_entry(e, font) == e.raw
                ndec += e.declared == len(e.lines)
                for ln in e.lines:
                    if ln.measurable:
                        wtot += 1
                        wok += text_width(_plain(ln.text), lang) == ln.width
    gate("every .MES on the disc parses and packs back byte for byte",
         nbank and npack == nbank and not parse_fail,
         f"{nbank} bank(s), {nent:,} entries"
         + (f"; {parse_fail[0][:60]}" if parse_fail else ""))
    gate("an entry re-encodes byte for byte from its decoded lines",
         nre == nent, f"{nre:,} of {nent:,}")
    gate("the header's count is the line count",
         ndec == nent,
         f"{ndec:,} of {nent:,} -- 0xFFF4 is an icon, not a break")
    gate("a text line's stored width recomputes from its characters",
         wok == wtot,
         f"{wok:,} of {wtot:,} in {len(fonts)} language(s)")

    # The property an editor rests on: what `show` prints is what `set` reads.
    # 258 French lines carry a real backslash and 6,304 lines carry an icon
    # whose width is not a sum over characters, so both need notation rather
    # than luck.
    from acx_mes.mes import _parse_source, _cells
    rt = rtot = 0
    for rel, recs in sorted(regions.items()):
        lang = _lang_of(rel)
        font = fonts[lang]
        for n, blob in sorted(recs.items()):
            if not n.endswith(".MES"):
                continue
            for e in Bank.parse(blob, font, n).entries.values():
                for ln in e.lines:
                    rtot += 1
                    back = _parse_source(ln.source(), lang)
                    rt += (len(back.segs) == len(ln.segs)
                           and back.width == ln.width
                           and all(x.kind == y.kind and x.params == y.params
                                   and _cells(x.text, font) == _cells(y.text, font)
                                   for x, y in zip(back.segs, ln.segs)))
    gate("a line printed as source reads back as the same line",
         rt == rtot, f"{rt:,} of {rtot:,}")

    # G7 -- the mixer runs and moves something on a stock aircraft
    ar = Archive(game, stock=True)
    craft = scene.load_aircraft(ar, 2, "P")
    mx = Mixer(craft.model)
    mx.inputs[1] = 100.0
    moved = 0
    if mx.usable:
        rest = [b.local for b in craft.model.bones]
        posed = mx.pose()
        import numpy as np
        moved = sum(1 for a, b in zip(rest, posed)
                    if np.abs(np.asarray(a) - np.asarray(b)).max() > 1e-6)
    gate("the .MPD mixer poses the control surfaces", moved > 0,
         f"{moved} bone(s) move at full pitch, "
         f"{sum(1 for r in mx.report() if r['moves'])} of "
         f"{len(mx.report())} rules live")

    # G8 -- the whole roster loads and every model flattens
    bad = []
    for i, _s, _l in scene.roster(ar):
        try:
            m = scene.load_aircraft(ar, i, None, 0).model
            if not m.meshes:
                bad.append(i)
        except Exception:                                      # noqa: BLE001
            bad.append(i)
    gate("every aircraft on the disc loads", not bad,
         f"{len(scene.roster(ar))} aircraft" if not bad else str(bad))

    # G8b -- out-of-range values. Most of a 392-byte row is one-byte fields, so
    # `bar_speed = 999` is the first thing anybody tries; it has to name the
    # field rather than surfacing struct's "'B' format requires 0 <= number
    # <= 255", which names neither the field nor the row.
    from acx_plane.project import ProjectError
    named = clamped = 0
    for label, value in (("bar_speed", 999), ("weapon_slot_0", -1),
                         ("gun_type", 200), ("durability", 99999),
                         ("price", -5), ("thrust", "fast")):
        p3 = Project(c, REPLACE, 11)
        try:
            p3.set_stat(11, label, value)
        except ProjectError as e:
            named += label in str(e)
        if label != "thrust":
            got = p3.set_stat(11, label, value, clamp=True)
            lo, hi = stats_mod.limits_for(label)
            clamped += lo <= got <= hi
    # and the layer under it: a value that gets past the project anyway has to
    # come back naming the record, the row and the field
    from acx_fmt import schema as _schema
    rows = t.read(c.pl_param)
    rows[11]["bar_speed"] = 999
    try:
        t.write(c.pl_param, rows)
        msg = ""
    except _schema.SchemaError as e:
        msg = str(e)
    gate("an out-of-range value names the field, not the struct format",
         named == 6 and clamped == 5
         and "bar_speed" in msg and "row 11" in msg and "0 .. 255" in msg,
         msg[:88] or "no error raised")

    # G9 -- the art pipeline, round-tripped through this aircraft's own art.
    # Exporting FIG02 and importing it back is the strongest available check
    # that the importer, the four writers and the retargeting all agree: what
    # comes out has to parse as the format it claims to be.
    import tempfile
    from acxmodel import anm as anm_mod, pdw as pdw_mod, pmd as pmd_mod
    from acxmodel.export import gltf as gltf_out
    from acxmodel import gltf_import
    with tempfile.TemporaryDirectory() as td:
        glb = str(Path(td) / "roundtrip.glb")
        png = str(Path(td) / "skin.png")
        src = scene.load_aircraft(ar, 2, "P", 0)
        gltf_out.write_glb(src.model, glb)
        sub = src.model.texture.images[0]
        pdw_mod.write_png(png, sub.width, sub.height, sub.rgba())

        from acx_plane.project import ArtEdit, SkinEdit
        p = Project(c, REPLACE, 11)
        p.name = "selftest-art"
        p.art.append(ArtEdit(path=glb, fit=True))
        p.skins.append(SkinEdit(path=png))
        try:
            art = build_mod.build(p, ar)
        except Exception as e:                                 # noqa: BLE001
            art = None
            gate("a glTF and a PNG become game records", False, repr(e))
        if art is not None:
            kinds = {"PMD": 0, "ANM": 0, "PDW": 0, "MPD": 0}
            broken = []
            for rec, data in art.assets.items():
                ext = rec.rpartition(".")[2].upper()
                try:
                    if ext == "PMD":
                        m = pmd_mod.parse(data, rec)
                        assert m.batches and m.bones
                    elif ext == "ANM":
                        a2 = anm_mod.parse(data, rec)
                        assert a2.nodes
                    elif ext == "PDW":
                        t2 = pdw_mod.parse(data, rec)
                        assert t2.images and t2.images[0].rgba()
                    elif ext == "MPD":
                        from acxmodel import mpd as mpd_mod
                        assert mpd_mod.parse(data, rec).slots
                    else:
                        continue
                    kinds[ext] = kinds.get(ext, 0) + 1
                except Exception as e:                         # noqa: BLE001
                    broken.append(f"{rec}: {e}")
            gate("a glTF and a PNG become game records that parse back",
                 not broken and kinds["PMD"] and kinds["ANM"] and kinds["PDW"],
                 ", ".join(f"{k} x{v}" for k, v in kinds.items() if v)
                 or "; ".join(broken[:2]))
            # Export is the other half of the loop, and the button called a
            # function that does not exist. Both writers, both containers.
            exported = []
            for ext, writer in ((".glb", gltf_out.write_glb),
                                (".gltf", gltf_out.write_gltf)):
                q = str(Path(td) / ("export" + ext))
                try:
                    writer(src.model, q)
                    exported.append(Path(q).exists() and
                                    Path(q).stat().st_size > 0)
                except Exception:                              # noqa: BLE001
                    exported.append(False)
            gate("a model exports to both glTF containers",
                 all(exported) and len(exported) == 2,
                 ".glb and .gltf")

            # Every level, and each one has to reimport on its own -- they do
            # not share a skeleton, so a merged file could not.
            from acx_plane import artexport
            edir = Path(td) / "lods"
            edone, efailed = artexport.export_all(ar, 2, edir)
            want = set(scene.available_lods(ar, 2))
            got = {d["lod"] for d in edone}
            back = 0
            for d in edone:
                try:
                    _mm, _tt, _ii = gltf_import.load(
                        d["path"],
                        pmd_mod.parse(ar.get(f"FIG02{d['lod']}.PMD"), "x"),
                        fit=True)
                    back += 1 if _mm else 0
                except Exception:                              # noqa: BLE001
                    pass
            gate("every level of detail exports, and each imports back",
                 got == want and not efailed and back == len(edone),
                 f"{len(edone)} file(s): {' '.join(sorted(got))}")

            # An import with animations but no skin used to lose every one of
            # them without a word, which reads as the importer ignoring the
            # file. The donor's bones stand in when the node names match.
            import json as _json, struct as _struct
            raw = Path(glb).read_bytes()
            jn = _struct.unpack_from("<I", raw, 12)[0]
            gdoc = _json.loads(raw[20:20 + jn])
            gbin = raw[20 + jn:]
            gdoc.pop("skins", None)
            for _nd in gdoc.get("nodes", []):
                _nd.pop("skin", None)
            gjs = _json.dumps(gdoc).encode()
            gjs += b" " * (-len(gjs) % 4)
            noskin = (b"glTF" + _struct.pack("<II", 2, 20 + len(gjs) + len(gbin))
                      + _struct.pack("<I", len(gjs)) + b"JSON" + gjs + gbin)
            nsp = str(Path(td) / "noskin.glb")
            Path(nsp).write_bytes(noskin)

            from acxmodel import pmd as _pmd
            _donor = _pmd.parse(ar.get("FIG02P.PMD"), "FIG02P.PMD")
            _m, _t, _info = gltf_import.load(nsp, _donor, fit=True)
            gate("a glTF with animations but no skin keeps them",
                 len(_info["clips"]) == len(gdoc.get("animations", []))
                 and _info["clips_on_donor_skeleton"],
                 f"{len(_info['clips'])} clip(s) read against the donor's bones")

            pn = Project(c, REPLACE, 2)
            pn.name = "selftest-noskin"
            pn.art.append(ArtEdit(path=nsp, fit=True))
            an = build_mod.build(pn, ar)
            gate("and they reach the build as .ANM records",
                 any(r.endswith(".ANM") for r in an.assets)
                 and any("no skin in the file" in w for w in an.warnings),
                 f"{sum(1 for r in an.assets if r.endswith('.ANM'))} .ANM, "
                 f"reported in the build summary")

            # The game's own models are the standard: exporting one and
            # importing it onto a *different* aircraft has to keep every
            # control surface working. Aircraft do not share bone names -- only
            # BODY and HACH are common to all 41 -- so this only holds because
            # the mixer travels inside the glTF.
            from acx_plane.glview import Mixer
            trans_ok, trans_bad = 0, []
            for a, b in ((2, 11), (11, 29), (29, 2), (36, 2), (2, 36),
                         (0, 2), (30, 11), (19, 3)):
                try:
                    gp = str(Path(td) / f"tx{a}.glb")
                    if not Path(gp).exists():
                        gltf_out.write_glb(
                            scene.load_aircraft(ar, a, "P", 0).model, gp)
                    pt = Project(c, REPLACE, b)
                    pt.name = "selftest-transplant"
                    pt.art.append(ArtEdit(path=gp, lods=("P",), fit=True))
                    ov, _w = build_mod.preview_records(pt, ar)
                    cr = scene.load_aircraft(
                        build_mod.PreviewArchive(ar, ov), b, "P", 0)
                    mx = Mixer(cr.model)
                    n = len(mx.slot_bones)
                    live = sum(1 for sb in mx.slot_bones if sb)
                    if n and live == n:
                        trans_ok += 1
                    else:
                        trans_bad.append(f"FIG{a:02d}->FIG{b:02d} {live}/{n}")
                except Exception as ex:                        # noqa: BLE001
                    trans_bad.append(f"FIG{a:02d}->FIG{b:02d} {ex}"[:40])
            # Binding the rules is not the same as the model moving. The
            # clips carry each aircraft's own record name, so a transplant
            # offered FIG02P00.ANM for a record called FIG11P00.ANM, matched
            # nothing, and fell back to the target's clip -- which has no node
            # for the new bones, so every control surface held a bind pose
            # while the mixer reported itself fully bound.
            import numpy as _np
            still = []
            for a, b in ((2, 11), (11, 2), (29, 2), (36, 2), (0, 2)):
                gp = str(Path(td) / f"tx{a}.glb")
                if not Path(gp).exists():
                    gltf_out.write_glb(
                        scene.load_aircraft(ar, a, "P", 0).model, gp)
                pt = Project(c, REPLACE, b)
                pt.name = "selftest-pose"
                pt.art.append(ArtEdit(path=gp, lods=("P",), fit=True))
                ov, _w = build_mod.preview_records(pt, ar)
                cr = scene.load_aircraft(
                    build_mod.PreviewArchive(ar, ov), b, "P", 0)
                mx = Mixer(cr.model)
                mx.inputs[1] = 50.0
                p1 = mx.pose()
                mx.inputs[1] = 100.0
                p2 = mx.pose()
                d = max(float(_np.abs(_np.asarray(x) - _np.asarray(y)).max())
                        for x, y in zip(p1, p2))
                if d <= 1e-6:
                    still.append(f"FIG{a:02d}->FIG{b:02d}")
            gate("and the control-surface sliders actually move it",
                 not still,
                 "5 transplant(s) respond to pitch"
                 if not still else "frozen: " + ", ".join(still))

            gate("a model transplanted onto another aircraft keeps its "
                 "control surfaces",
                 not trans_bad,
                 f"{trans_ok} transplant(s), every rule bound"
                 if not trans_bad else "; ".join(trans_bad[:3]))

            # A new slot's art must land on the new row. It used to be
            # written to the donor's records, so the imported model replaced
            # the aircraft it was borrowed from and the new slot kept its
            # clone.
            ps = Project(c, NEW_SLOT, 42)
            ps.name = "selftest-slot-art"
            ps.donor = 29
            ps.art.append(ArtEdit(path=glb, fit=True))
            ps.skins.append(SkinEdit(path=png))
            sa = build_mod.build(ps, ar)
            donor_hit = sorted(r for r in sa.assets if "FIG" in r.upper())
            on_new = sorted(r for r in sa.new
                            if r.endswith(".PMD") and r.startswith("FIG42"))
            gate("a new slot's imported art lands on the new row, not the "
                 "donor",
                 not donor_hit and "FIG42P.PMD" in on_new,
                 f"{len(on_new)} FIG42 model(s) in new/, "
                 f"{len(donor_hit)} donor record(s) replaced")
            gate("the import overrides the clone rather than sitting beside it",
                 sa.new.get("FIG42P.PMD") != ar.get("FIG29P.PMD")
                 and sa.new.get("FIG42B.PMD") == ar.get("FIG29B.PMD"),
                 "FIG42P is the import, FIG42B is still the clone")
            over, _ovw = build_mod.preview_records(ps, ar)
            gate("the viewport preview is the art that will ship",
                 "FIG29P.PMD" in over
                 and over["FIG29P.PMD"] == sa.new["FIG42P.PMD"],
                 f"{len(over)} record(s) overlaid on the stock archive")
            gate("the skin overrides the glTF's own texture rather than "
                 "racing it",
                 all("256x256 skin" in w or "skin" not in w
                     for _r, w in art.actions if _r.endswith(".PDW")),
                 f"{sum(1 for r, _w in art.actions if r.endswith('.PDW'))} "
                 f".PDW record(s), written once each")

    # G10 -- the generated Lua, against the two mistakes that are easy to make
    scripts = dict(out.scripts)
    scripts.update(out2.scripts)
    scripts["probe.lua"] = lua_mod.emit_stat_probe(
        [f.off for f in stats_mod.fields()
         if f.is_float and f.off < 288 and not f.traced])
    bad = []
    for fn, text in scripts.items():
        for n, line in enumerate(text.splitlines(), 1):
            if "%%" in line:
                bad.append(f"{fn}:{n} has a stray %% -- Lua is not printf")
            if "acx.log(" in line and "," in line.split("acx.log(", 1)[1] \
                    and "string.format" not in line:
                bad.append(f"{fn}:{n} calls acx.log printf-style; it "
                           f"concatenates its arguments instead")
    gate("the generated Lua avoids the two formatting traps", not bad,
         "; ".join(bad[:2]) or f"{len(scripts)} script(s)")
    luac = _find_luac()
    if luac:
        import subprocess
        with tempfile.TemporaryDirectory() as td:
            paths = []
            for fn, text in scripts.items():
                q = Path(td) / fn
                q.write_text(text, encoding="utf-8")
                paths.append(str(q))
            r = subprocess.run([luac] + paths, capture_output=True, text=True)
            ok = r.returncode == 0
            gate("the generated Lua compiles", ok,
                 f"{len(paths)} script(s) through {Path(luac).name}" if ok
                 else (r.stdout + r.stderr).strip().replace("\n", " ")[:110])

    # G11 -- the GUI itself, offscreen
    if deep:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6 import QtWidgets
            from acx_plane.ui import Window
            app = QtWidgets.QApplication.instance() \
                or QtWidgets.QApplication([])
            w = Window(game, 11)
            seen = 0
            for fig in (0, 2, 11, 30, 39, CEILING_ROW, FLOOR_ROW):
                w.select(fig)
                seen += w.stat_tree.topLevelItemCount() > 0
            w._refresh_build(deep=True)
            for i in range(w.tabs.count()):
                w.tabs.setCurrentIndex(i)
            app.processEvents()
            gate("the window builds and every panel fills", seen == 7,
                 f"{seen}/7 rows, {w.tabs.count()} tabs")

            # the clip transport: picking one has to actually pose the model
            import numpy as np
            w.select(2)
            rest = [np.array(p, copy=True) for p in w.view.palette]
            moved = 0
            if w.clip_box.count() > 1:
                w.clip_box.setCurrentIndex(1)
                w.frame_slider.setValue(w.frame_slider.maximum() // 2)
                app.processEvents()
                moved = sum(1 for a, b in zip(rest, w.view.palette)
                            if np.abs(a - b).max() > 1e-6)
            gate("picking a clip and scrubbing poses the aircraft", moved > 0,
                 f"{w.clip_box.count() - 1} clip(s), {moved} bone(s) move at "
                 f"frame {w.frame_slider.value()}")
        except Exception as e:                                 # noqa: BLE001
            gate("the window builds and every panel fills", False, repr(e))

    print(f"\n{checks} checks, {fails} failure(s)")
    return 1 if fails else 0


def _find_luac():
    """A Lua compiler, if the machine has one.

    The runtime bundles Lua 5.4 sources, so a checker is a `gcc -o luacheck
    third_party/lua/*.c` away; this looks for that and for a stock luac. The
    gate is skipped rather than failed when neither is there, because a syntax
    check should not be the reason a selftest cannot run."""
    import os
    import shutil
    env = os.environ.get("ACX_LUAC")
    if env and Path(env).is_file():
        return env
    root = repo_root()
    if root:
        for name in ("luacheck.exe", "luacheck", "luac.exe", "luac"):
            p = root / "build" / name
            if p.is_file():
                return str(p)
    for name in ("luac", "luac5.4", "luac54", "lua", "lua5.4"):
        p = shutil.which(name)
        if p:
            return p
    return None


def _scan(t, payload, position):
    """sub_1C4E8, reimplemented: find the row holding position+1, stop at -1."""
    i = 0
    while True:
        if t.read_row(payload, i)["hangar_order"] == position + 1:
            return i
        i += 1
        if i >= t.rows(payload):
            return -1
        if t.read_row(payload, i)["hangar_order"] == -1:
            return -1



def cmd_export(a) -> int:
    """An aircraft's art back out as glTF, one file per level of detail."""
    from acx_plane import artexport
    from acx_plane.paths import ensure_acxmodel
    ensure_acxmodel()
    from acxmodel import Archive
    ar = Archive(_game(a), stock=True)
    ext = "." + a.format
    try:
        done, failed = artexport.export_all(
            ar, a.row, a.out, a.colour, ext,
            lods=[a.lod.upper()] if a.lod else None)
    except artexport.ExportError as e:
        print("error:", e, file=sys.stderr)
        return 1
    print(chr(10).join(artexport.summary(done, failed)))
    return 1 if failed and not done else 0


# ---------------------------------------------------------------------------

COMMANDS = ("gui", "show", "envelope", "loadout", "surfaces", "newslot",
            "probe", "fields", "export")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # `acxplane.py <game>` and `acxplane.py <game> --selftest` are the two
    # forms people will type first, so a leading word that is not a command
    # means "open the GUI on this tree".
    if not argv or argv[0].startswith("-") or argv[0] not in COMMANDS:
        argv = ["gui"] + argv

    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("gui")
    p.add_argument("game", nargs="?")
    p.add_argument("--fig", type=int, default=11)
    p.add_argument("--lang", default="EN")
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--deep", action="store_true",
                   help="drive the GUI offscreen in the selftest too")
    p.add_argument("--screenshot", metavar="PNG",
                   help="render one frame, save it, and exit")
    p.add_argument("--pitch", type=float,
                   help="with --screenshot: the pitch input to pose with")
    p.set_defaults(fn=None)

    p = sub.add_parser("show")
    p.add_argument("game", nargs="?")
    p.add_argument("row", type=int)
    p.add_argument("--lang", default="EN")
    p.add_argument("--group")
    p.add_argument("--notes", action="store_true")
    p.set_defaults(fn=cmd_show)

    p = sub.add_parser("envelope")
    p.add_argument("game", nargs="?")
    p.add_argument("row", type=int)
    p.add_argument("--lang", default="EN")
    p.set_defaults(fn=cmd_envelope)

    p = sub.add_parser("loadout")
    p.add_argument("game", nargs="?")
    p.add_argument("row", type=int)
    p.add_argument("--lang", default="EN")
    p.set_defaults(fn=cmd_loadout)

    p = sub.add_parser("surfaces")
    p.add_argument("game", nargs="?")
    p.add_argument("row", type=int)
    p.add_argument("--lod", default="P")
    p.add_argument("--pitch", type=float)
    p.add_argument("--roll", type=float)
    p.add_argument("--yaw", type=float)
    p.add_argument("--speed", type=float)
    p.set_defaults(fn=cmd_surfaces)

    p = sub.add_parser("newslot")
    p.add_argument("game", nargs="?")
    p.add_argument("--lang", default="EN")
    p.add_argument("--row", type=int, default=42)
    p.add_argument("--donor", type=int, default=2)
    p.add_argument("--art", type=int, default=None,
                   help="clone the art from this row; the donor "
                        "by default, which is almost always right")
    p.add_argument("--name")
    p.add_argument("--mod")
    p.add_argument("--price", type=int)
    p.add_argument("--out")
    p.set_defaults(fn=cmd_newslot)

    p = sub.add_parser("probe")
    p.add_argument("game", nargs="?")
    p.add_argument("--out")
    p.set_defaults(fn=cmd_probe)

    p = sub.add_parser("fields")
    p.add_argument("game", nargs="?")
    p.set_defaults(fn=cmd_fields)

    p = sub.add_parser("export")
    p.add_argument("game", nargs="?")
    p.add_argument("row", type=int)
    p.add_argument("--out", default=".", help="directory to write into")
    p.add_argument("--lod", help="one level of detail; default is all of them")
    p.add_argument("--colour", type=int, default=0)
    p.add_argument("--format", default="glb", choices=("glb", "gltf"))
    p.set_defaults(fn=cmd_export)

    a = ap.parse_args(argv)
    if getattr(a, "selftest", False):
        return selftest(_game(a), a.deep)
    if getattr(a, "fn", None):
        return a.fn(a) or 0
    return run_gui(_game(a), a.fig, a.lang,
                   getattr(a, 'screenshot', None),
                   getattr(a, 'pitch', None))


if __name__ == "__main__":
    raise SystemExit(main())
