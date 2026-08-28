#!/usr/bin/env python3
"""acxfmt.py -- the schema-driven side of the toolkit.

    python acxfmt.py list
    python acxfmt.py check    <game>                 every schema against the disc
    python acxfmt.py show     <game> PL_PARAM.PRM --row 11
    python acxfmt.py dump     <game> WPN_PRM.PRM  out.json
    python acxfmt.py apply    <game> WPN_PRM.PRM  edited.json  mods/mine/assets/
    python acxfmt.py diff     <game> PL_PARAM.PRM mods/mine/assets/PL_PARAM.PRM
    python acxfmt.py grow     <game> WND_PRM.PRM 56 mods/mine/assets/ --clone 2
    python acxfmt.py mission  <game> MS00_09
    python acxfmt.py grow-section <game> MS00_09 OBJ.OMD 0 4 out/ --clone 2
    python acxfmt.py gen-c    <repo>                 regenerate the runtime tables

A table is described once, in acx_fmt/schemas/*.toml.  `gen-c` emits the C the
in-game editor reads, so adding a field means editing one TOML file rather than
keeping a Python description and a C description in step by hand.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acx_fmt import schema                                     # noqa: E402
from acx_rec import record                                     # noqa: E402

CTYPE = {"f32": "PF_F32", "u8": "PF_U8", "s8": "PF_S8", "u16": "PF_U16",
         "s16": "PF_S16", "u32": "PF_U32", "s32": "PF_S32", "str": "PF_STR"}
CLIVE = {"inplace": "LIVE_INPLACE", "copy": "LIVE_COPY", "reopen": "LIVE_REOPEN"}


def payloads_of(game, table):
    """Every copy of the record.  Most tables ship once; OBJ.OMD ships per
    mission and MMES once per language, and a schema is only trustworthy if it
    holds for all of them."""
    names = [table.record] + list(getattr(table, "aliases", []))
    hits = []
    for n in names:
        hits += record.find(game, n)
    if not hits:
        raise SystemExit(f"{table.record} is not in {game}")
    if table.region:
        keep = [h for h in hits if h[0].upper() == table.region.upper()]
        if keep:
            hits = keep
    return [(rel, r.payload()) for rel, r in hits]


def payload_of(game, table):
    return payloads_of(game, table)[0][1]


def cmd_list(a):
    for rec, t in sorted(schema.load_all().items()):
        if t.kind == "sections":
            described = [i for i, x in sorted(t.sections.items()) if x.fields]
            fields = sum(len(x.fields) for x in t.sections.values())
            print(f"{rec:16s} {t.title:14s} sections {len(t.sections):>3}  "
                  f"{fields:>3} fields  live={t.live:<8} "
                  f"described {described}")
        else:
            print(f"{rec:16s} {t.title:14s} stride   {t.stride:>3}  "
                  f"{len(t.fields):>3} fields  live={t.live}")
    return 0


def cmd_check(a):
    """Every schema against every copy of its record on the disc.

    A schema that holds for one file and not the other 132 is not a schema,
    so section tables are checked against all of them."""
    tables = schema.load_all()
    bad = 0
    for rec, t in sorted(tables.items()):
        copies = payloads_of(a.game, t)
        if t.kind == "sections":
            failed, recs, strides = [], 0, {}
            for rel, payload in copies:
                try:
                    v = t.validate(payload)
                except Exception as e:                        # noqa: BLE001
                    failed.append((rel, str(e)))
                    continue
                recs += v["records"]
                for i, _c, _s, st in t.spans(payload):
                    if st:
                        strides.setdefault(i, set()).add(st)
            if failed:
                bad += 1
                print(f"FAIL {rec:16s} {len(failed)} of {len(copies)} copies")
                for rel, why in failed[:3]:
                    print(f"       {rel}: {why}")
            else:
                described = sum(1 for s in t.sections.values() if s.fields)
                print(f"ok   {rec:16s} {len(copies):>4} copies, "
                      f"{recs:>5} records, strides all consistent; "
                      f"{described} of {len(t.sections)} sections described")
            continue

        rel, payload = copies[0]
        try:
            v = t.validate(payload)
        except Exception as e:                                # noqa: BLE001
            print(f"FAIL {rec}: {e}")
            bad += 1
            continue
        print(f"ok   {rec:16s} {v['rows']:>4} rows x {t.stride:<4} "
              f"= {v['used']:>6} of {v['bytes']:>6} B, slack {v['slack']:>2}   "
              f"{v['named']:>2} named, {v['traced']:>2} traced, "
              f"{100*v['coverage']:.0f}% of a row described")
    return 1 if bad else 0


def cmd_show(a):
    t = schema.get(a.record)
    payload = payload_of(a.game, t)
    if t.kind == "sections":
        for i, count, start, stride in t.spans(payload):
            sec = t.sections.get(i)
            nm = sec.name if sec else "?"
            print(f"--- section {i:>2} {nm:<14} {count:>4} x {stride:<3} "
                  f"at +{start}")
            if not count or not (sec and sec.fields):
                continue
            rows = t.read_section(payload, i)
            idx = range(len(rows)) if a.row is None else [a.row]
            for r in idx:
                if r >= len(rows):
                    break
                bits = []
                for f in sec.fields:
                    v = rows[r][f.label]
                    bits.append(f"{f.label}={v:.6g}" if isinstance(v, float)
                                else f"{f.label}={v}")
                print(f"   [{r:>3}] " + "  ".join(bits))
        return 0
    rows = t.read(payload)
    idx = range(len(rows)) if a.row is None else [a.row]
    for i in idx:
        print(f"--- {t.record} row {i} ---")
        for f in t.fields:
            v = rows[i][f.label]
            real = f"  = {v * f.scale:.6g} {f.unit}" if f.scale else ""
            tier = "traced" if f.traced else ("inferred" if f.note else "-")
            print(f"  +{f.off:<4} {f.type:<4} {f.label:<22} {v!r:>14}{real}"
                  f"   [{tier}]")
            if a.notes and f.note:
                print(f"        {f.note}")
    return 0


def cmd_dump(a):
    t = schema.get(a.record)
    Path(a.out).write_text(t.to_json(payload_of(a.game, t)), encoding="utf-8")
    print(f"wrote {a.out}")
    return 0


def cmd_apply(a):
    t = schema.get(a.record)
    payload = payload_of(a.game, t)
    out = t.from_json(payload, Path(a.json).read_text(encoding="utf-8"))
    dest = Path(a.dest)
    if dest.is_dir() or not dest.suffix:
        dest.mkdir(parents=True, exist_ok=True)
        dest = dest / t.record
    dest.write_bytes(out)
    n = sum(1 for _ in t.diff(payload, out))
    print(f"wrote {dest} ({len(out):,} bytes, {n} field(s) changed from stock)")
    return 0


def cmd_diff(a):
    t = schema.get(a.record)
    base = payload_of(a.game, t)
    other = Path(a.other).read_bytes()
    d = t.diff(base, other)
    for i, f, va, vb in d:
        real = ""
        if f.scale:
            real = f"   ({va * f.scale:.6g} -> {vb * f.scale:.6g} {f.unit})"
        print(f"row {i:>3}  +{f.off:<4} {f.label:<22} {va!r} -> {vb!r}{real}")
    print(f"{len(d)} described field(s) differ")
    if len(base) != len(other):
        print(f"note: sizes differ, {len(base):,} vs {len(other):,}")
    return 0


def cmd_grow(a):
    """Add rows so a mod can author content the disc never had.

    Nothing bounds-checks these counts, so growing is legal; the record simply
    gets bigger, and the mod loader places any-size records in the mod heap."""
    t = schema.get(a.record)
    payload = payload_of(a.game, t)
    out = t.grow(payload, a.rows, a.clone)
    dest = Path(a.dest)
    if dest.is_dir() or not dest.suffix:
        dest.mkdir(parents=True, exist_ok=True)
        dest = dest / t.record
    dest.write_bytes(out)
    print(f"wrote {dest}: {t.rows(payload)} -> {t.rows(out)} rows, "
          f"{len(payload):,} -> {len(out):,} bytes"
          + (f", cloned from row {a.clone}" if a.clone is not None else ", zeroed"))
    return 0


CLEAR_KIND = {0: "terminator", 1: "score reaches", 2: "sub_11DA18 (result dropped)",
              3: "player reaches an area", 4: "counter >=", 5: "counter <=",
              6: "survive (seconds)"}
FAIL_KIND = {0: "terminator", 1: "destroyed / out of bounds / out of time",
             2: "player destroyed", 3: "player leaves the area",
             4: "time runs out", 5: "counter >=", 6: "counter <="}
TRIG = {45: "at frame", 46: "object destroyed", 47: "timer", 48: "player near",
        49: "objects near", 50: "altitude", 51: "object state",
        52: "state and", 53: "state or", 54: "object value", 55: "object hp",
        56: "difficulty"}


def _mission_pair(game, mid):
    """The OBJ.OMD and MIS.OMD of one mission, by id like MS00_09."""
    want = mid.upper()
    obj = mis = None
    for rel, r in record.iter_records(game):
        base = rel.rsplit("/", 1)[-1].upper()
        if not base.startswith(want):
            continue
        if r.name.upper() in ("OBJ.OMD", "MINIOBJ.OMD"):
            obj = (rel, r.payload())
        elif r.name.upper() in ("MIS.OMD", "MINIMIS.OMD"):
            mis = (rel, r.payload())
    return obj, mis


def cmd_mission(a):
    """Everything a mission is, read through the schemas."""
    ot = schema.get("OBJ.OMD")
    mt = schema.get("MIS.OMD")
    obj, mis = _mission_pair(a.game, a.mission)
    if not obj or not mis:
        raise SystemExit(f"{a.mission}: found "
                         f"{'OBJ' if obj else ''}{'MIS' if mis else ''} only")
    orel, op = obj
    mrel, mp = mis
    print(f"{a.mission}  {orel}")

    st = mt.read_section(mp, 0)[0]
    secs = st["time_limit"] / 30.0
    print(f"\n  settings")
    print(f"    time limit   {st['time_limit']} frames = {int(secs)//60}:"
          f"{int(secs)%60:02d}")
    print(f"    phases       {'two' if st['two_phase'] else 'one'}")
    half = st["area_width"] / 2 + 10240
    print(f"    combat area  {st['area_width']:.0f} x {st['area_depth']:.0f} "
          f"centred ({st['area_centre_x']:.0f}, {st['area_centre_z']:.0f})")
    print(f"                 box x {st['area_centre_x']-half:.0f}.."
          f"{st['area_centre_x']+half:.0f}  z {st['area_centre_z']-half:.0f}.."
          f"{st['area_centre_z']+half:.0f}")
    print(f"    event frame  {st['event_frame']}")

    for idx, what, kinds in ((2, "you win when (phase 0)", CLEAR_KIND),
                             (3, "you win when (phase 2)", CLEAR_KIND),
                             (4, "you lose if (phase 0)", FAIL_KIND),
                             (5, "you lose if (phase 2)", FAIL_KIND)):
        rows = mt.read_section(mp, idx)
        live = [r for r in rows if r["kind"] != 0]
        if not live:
            continue
        print(f"\n  {what}")
        for r in live:
            k = kinds.get(r["kind"], f"kind {r['kind']}")
            extra = ""
            if r["kind"] in (4, 5) or (kinds is FAIL_KIND and r["kind"] in (5, 6)):
                extra = f" counter {r['counter']} vs {r['threshold_easy']}"
            elif r["kind"] in (1, 6):
                extra = f" {r['threshold_easy']}"
            delay = (f"  (result held {r['result_delay']} frames)"
                     if r["result_delay"] else "")
            print(f"    - {k}{extra}{delay}")

    rows = ot.read_section(op, 0)
    sides = {}
    scored = 0
    for r in rows:
        sd = r["side_and_scored"] & 0x7F
        sides[sd] = sides.get(sd, 0) + 1
        scored += 1 if r["side_and_scored"] & 0x80 else 0
    names = {0: "friendly", 1: "enemy", 2: "neutral"}
    print(f"\n  {len(rows)} placements: "
          + ", ".join(f"{n} {names.get(k, k)}" for k, n in sorted(sides.items())))
    print(f"    {scored} carry the scored bit "
          f"(the clear counter's target, when the mission is scored)")
    nodes = ot.read_section(op, 10)
    routes = ot.read_section(op, 11)
    moves = sum(1 for n in nodes if n["node_type"] == 1)
    print(f"    {len(routes)} routes over {len(nodes)} nodes "
          f"({moves} of them positioned move nodes)")

    print(f"\n  script  {mrel}")
    total = 0
    for i in sorted(TRIG):
        n = len(mt.read_section(mp, i))
        total += n
        if n:
            print(f"    {n:>3} x {TRIG[i]}")
    acts = sum(len(mt.read_section(mp, i)) for i in range(12, 45))
    print(f"    {total} triggers driving {acts} action records")
    return 0


def cmd_grow_section(a):
    t = schema.get(a.record)
    if t.kind != "sections":
        raise SystemExit(f"{a.record} is not a section table")
    obj, mis = _mission_pair(a.game, a.mission)
    pick = obj if t.record.endswith("OBJ.OMD") else mis
    if not pick:
        raise SystemExit(f"{a.mission}: {t.record} not found")
    rel, payload = pick
    out = t.grow_section(payload, a.section, a.rows, a.clone)
    dest = Path(a.dest)
    if dest.is_dir() or not dest.suffix:
        dest.mkdir(parents=True, exist_ok=True)
        dest = dest / t.record
    dest.write_bytes(out)
    b = [c for i, c, _s, _st in t.spans(payload) if i == a.section][0]
    c = [c for i, c, _s, _st in t.spans(out) if i == a.section][0]
    print(f"wrote {dest}: section {a.section} {b} -> {c} records, "
          f"{len(payload):,} -> {len(out):,} bytes"
          + (f", cloned from record {a.clone}" if a.clone is not None
             else ", zeroed"))
    return 0


def _catalogue(game):
    """CONT.PRM names, MODEL.PRM containers, and NPCOBJ.OMD's section 0."""
    cont = schema.get("CONT.PRM")
    model = schema.get("MODEL.PRM")
    npc = schema.get("NPCOBJ.OMD")
    names = [r["name"] for r in cont.read(payload_of(game, cont))]
    models = [r["container"] for r in model.read(payload_of(game, model))]
    npcp = payload_of(game, npc)
    units = npc.read_section(npcp, 0)
    return names, models, units, npc, npcp


def _container(models, idx):
    """What sub_162EF4 asks the archive for, given a MODEL.PRM index."""
    if idx == 255:
        return "(no model)"
    if idx >= len(models):
        return f"(model {idx} out of range)"
    if idx >= 40:
        return models[idx]
    return f"OTHR{idx:02d} + OT{idx:02d}C0..C3"


SENTINEL = 34


def _action_text(t, payload, counts, op, param):
    """One action, as close to English as the decode allows."""
    if op == SENTINEL:
        return None
    sec = 12 + op
    if not 0 <= op <= 32 or param >= counts.get(sec, 0):
        return "opcode " + str(op) + " param " + str(param) + " (out of range)"
    rec = t.read_section(payload, sec)[param]
    nm = t.sections[sec].name
    g = rec.get
    if nm == "act04_spawn":
        return "spawn object " + str(g("object"))
    if nm == "act09_destroy":
        return "destroy object " + str(g("object"))
    if nm == "act0a_damage":
        return "damage object " + str(g("object")) + " by " + str(g("delta"))
    if nm == "act0b_counter_add":
        return "counter " + str(g("counter")) + " += " + str(g("value"))
    if nm == "act0c_counter_set":
        return "counter " + str(g("counter")) + " := " + str(g("value"))
    if nm == "act0f_counter_reset":
        return "counter " + str(g("counter")) + " := 0"
    if nm == "act0d_flag_set":
        return "set flag bit " + str(g("bit"))
    if nm == "act0e_flag_clear":
        return "clear flag bit " + str(g("bit"))
    if nm == "act07_set_route":
        return "object " + str(g("object")) + " takes route " + str(g("route"))
    if nm == "act08_restart_route":
        return "object " + str(g("object")) + " restarts its route"
    if nm == "act06_copy_motion":
        return ("object " + str(g("dst")) + " takes the motion of object "
                + str(g("src")))
    if nm == "act05_move":
        return ("move object " + str(g("object")) + " to ("
                + format(g("x"), ".0f") + ", " + format(g("y"), ".0f") + ", "
                + format(g("z"), ".0f") + ")")
    if nm == "act01_message_list":
        ids = [i for i in g("ids") if i != 255]
        return "radio lines " + ", ".join(str(i) for i in ids)
    if nm == "act02_message_range":
        return ("radio lines " + str(g("first")) + ".." + str(g("last")))
    if nm == "act14_state_set":
        return ("object " + str(g("object")) + " state |= 0x"
                + format(g("mask"), "x"))
    if nm == "act15_state_clear":
        return ("object " + str(g("object")) + " state &= ~0x"
                + format(g("mask"), "x"))
    if nm == "act16_branch_state":
        return ("if object " + str(g("object")) + " state & 0x"
                + format(g("mask"), "x") + ": set="
                + str(g("set_action")) + "/" + str(g("set_param"))
                + " clear=" + str(g("clear_action")) + "/"
                + str(g("clear_param")))
    if nm == "act18_value_add":
        return "object " + str(g("object")) + " value += " + str(g("delta"))
    if nm == "act19_flag_on":
        return "object " + str(g("object")) + " flag 0x1000 on"
    if nm == "act1a_flag_off":
        return "object " + str(g("object")) + " flag 0x1000 off"
    if nm == "act1e_rearm":
        return ("re-arm trigger section " + str(45 + g("section"))
                + " group " + str(g("group")))
    if nm == "act1d_rearm_batch":
        parts = []
        for i in range(4):
            s = g("section" + str(i))
            if s == 12:
                break
            parts.append(str(45 + s) + "/g" + str(g("group" + str(i))))
        return "re-arm " + ", ".join(parts) if parts else "re-arm (none)"
    if nm == "act20_presentation":
        m = g("mode")
        return ("presentation " + ("clear" if m == -1 else "variant " + str(m)))
    if nm == "act11_compare":
        return ("if counter " + str(g("counter")) + " vs " + str(g("value"))
                + ": >" + str(g("gt_action")) + "/" + str(g("gt_param"))
                + " =" + str(g("eq_action")) + "/" + str(g("eq_param"))
                + " <" + str(g("lt_action")) + "/" + str(g("lt_param")))
    return nm + "[" + str(param) + "]"


def _when_text(t, sec, row):
    """One trigger condition."""
    nm = t.sections[sec].name
    g = row.get
    if nm == "trig_at_frame":
        f = g("frame")
        return "at frame " + str(f) + " (" + format(f / 30.0, ".1f") + "s)"
    if nm == "trig_destroyed":
        return "object " + str(g("object")) + " is destroyed"
    if nm == "trig_timer":
        return "timer " + str(g("timer")) + " reaches " + str(g("value"))
    if nm == "trig_player_near":
        return ("the player comes within " + format(g("radius"), ".0f")
                + " of object " + str(g("object")))
    if nm == "trig_objects_near":
        return ("objects " + str(g("object_a")) + " and " + str(g("object_b"))
                + " come within " + format(g("distance"), ".0f"))
    if nm == "trig_altitude":
        return ("object " + str(g("object")) + " axis " + str(g("axis"))
                + " vs " + format(g("value"), ".0f"))
    if nm == "trig_object_state":
        return ("object " + str(g("object")) + " state & 0x"
                + format(g("mask"), "x"))
    if nm in ("trig_state_and", "trig_state_or"):
        join = " AND " if nm.endswith("and") else " OR "
        return ("object " + str(g("object_a")) + " state & 0x"
                + format(g("mask_a"), "x") + join + "object "
                + str(g("object_b")) + " state & 0x" + format(g("mask_b"), "x"))
    if nm == "trig_object_value":
        return "object " + str(g("object")) + " value == " + str(g("value"))
    if nm == "trig_object_hp":
        return "object " + str(g("object")) + " hp vs " + str(g("threshold"))
    if nm == "trig_difficulty":
        return "difficulty vs " + str(g("threshold"))
    return nm


PHASE = {0: "always", 1: "not in phase 2", 2: "phase 2 only", 3: "any",
         4: "phase 3 late"}


def cmd_script(a):
    """The mission's trigger script, read as when/then."""
    t = schema.get("MIS.OMD")
    _obj, mis = _mission_pair(a.game, a.mission)
    if not mis:
        raise SystemExit(a.mission + ": no MIS.OMD found")
    rel, p = mis
    counts = {i: c for i, c, _s, _st in t.spans(p)}
    print(a.mission + "  " + rel)
    total = 0
    for sec in range(45, 57):
        rows = t.read_section(p, sec)
        if not rows:
            continue
        print("")
        print("  " + t.sections[sec].name + "  (" + str(len(rows)) + ")")
        for n, row in enumerate(rows):
            slots = []
            for key in row:
                if key.endswith("action") or key == "action":
                    pk = key[:-6] + "param" if key != "action" else "action_param"
                    if pk in row:
                        slots.append((key, row[key], row[pk]))
            texts = []
            for key, op, param in slots:
                txt = _action_text(t, p, counts, op, param)
                if txt is None:
                    continue
                label = "" if key in ("action",) else key[:-7] + ": "
                texts.append(label + txt)
            if not texts:
                continue
            total += 1
            ph = PHASE.get(row.get("phase", 0), str(row.get("phase")))
            head = "    [" + str(n).rjust(3) + "] when " + _when_text(t, sec, row)
            if ph not in ("always", "any"):
                head += "  (" + ph + ")"
            print(head)
            for txt in texts:
                print("           then " + txt)
    print("")
    print("  " + str(total) + " rules with at least one action")
    return 0


def cmd_units(a):
    """Resolve every placeable unit through the chain sub_162EF4 walks."""
    names, models, units, npc, npcp = _catalogue(a.game)
    ot = schema.get("OBJ.OMD")

    def unit_of(cls, variant, objp):
        """placement (class, variant) -> a section-0 unit record, or None.

        Class 0 has no type table: section 0 of OBJ.OMD is the placements
        themselves, and the player's aircraft is chosen in the hangar rather
        than named by the mission.  So class 0 never resolves, by design."""
        if not 1 <= cls <= 9:
            return None
        try:
            rows = ot.read_section(objp, cls)
        except Exception:
            return None
        if not rows or variant >= len(rows):
            return None
        idx = rows[variant]["unit"]
        try:
            cls_rows = npc.read_section(npcp, cls)
        except Exception:
            return None
        if idx >= len(cls_rows):
            return None
        u = cls_rows[idx]["unit"]
        if u < 0 or u >= len(units):
            return None
        return u

    missions = record.find(a.game, "OBJ.OMD") + record.find(a.game, "MINIOBJ.OMD")
    if a.mission:
        want = a.mission.upper()
        missions = [(rel, r) for rel, r in missions
                    if rel.rsplit("/", 1)[-1].upper().startswith(want)]
        if not missions:
            raise SystemExit(a.mission + ": no OBJ.OMD found")

    seen = {}
    type_rows = 0
    resolved = unresolved = 0
    by_class = {}
    for rel, r in missions:
        objp = r.payload()
        for cls in range(1, 10):
            try:
                rows = ot.read_section(objp, cls)
            except Exception:
                continue
            for v in range(len(rows)):
                type_rows += 1
                u = unit_of(cls, v, objp)
                if u is None:
                    continue
                seen.setdefault(u, set()).add(cls)
        for p in ot.read_section(objp, 0):
            u = unit_of(p["class"], p["variant"], objp)
            if u is None:
                unresolved += 1
                by_class[p["class"]] = by_class.get(p["class"], 0) + 1
            else:
                resolved += 1

    # Three different counts, because "how many units are there" has three
    # three answers: catalogue entries, display names, and model containers.
    # docs/formats/mission-data.md quotes 101 distinct placeable units broken
    # down as 50 aircraft / 15 ship / 13 ground / 5 structure and the rest
    # markers -- a container-level count, which is the last of these.
    nm = set()
    md = set()
    for u in seen:
        rec = units[u]
        if rec["name"] < len(names):
            nm.add(names[rec["name"]])
        md.add(rec["model"])
    print(str(len(missions)) + " mission file(s), " + str(type_rows) +
          " type rows")
    print("  " + str(len(md)) + " distinct model containers  (what a person "
          "would call a kind of unit)")
    print("  " + str(len(nm)) + " distinct display names")
    print("  " + str(len(seen)) + " distinct catalogue entries of " +
          str(len(units)))
    print("placements: " + str(resolved) + " resolve to a name, " +
          str(unresolved) + " do not")
    if by_class:
        bits = ", ".join("class " + str(k) + " x" + str(v)
                         for k, v in sorted(by_class.items()))
        print("  unresolved by class: " + bits)

    if a.list:
        print("")
        for u in sorted(seen):
            rec = units[u]
            nm = names[rec["name"]] if rec["name"] < len(names) else "?"
            classes = ",".join(str(c) for c in sorted(seen[u]))
            print("  " + str(u).rjust(3) + "  " + nm.ljust(18) +
                  _container(models, rec["model"]).ljust(24) +
                  " class " + classes)
    return 0


def cmd_gen_c(a):
    """Emit the field tables the in-game editor reads.

    One source of truth: the schemas.  Keeping a C copy in step by hand is
    exactly the drift this is meant to prevent."""
    every = sorted(schema.load_all().items(), key=lambda kv: kv[1].title)
    # The in-game editor's AcxTable is a fixed-stride model; the OMD section
    # tables have no place in it and are skipped rather than mangled.
    tables = [t for _, t in every if t.kind == "table"]
    skipped = [t.record for _, t in every if t.kind != "table"]
    L = ['/* generated by modding_tools/acxfmt.py from acx_fmt/schemas/*.toml',
         ' * -- do not edit.  Add a field to the TOML and regenerate. */',
         '#include "datatables.h"', '']
    for n, t in enumerate(tables):
        L.append(f'/* {t.record} -- {t.title}, {t.stride}-byte rows */')
        L.append(f'static const TableField f_{n}[] = {{')
        for f in t.fields:
            name = f.name.replace('"', '\\"')
            note = f.note.replace('\\', '\\\\').replace('"', '\\"')
            scale = f"{f.scale!r}" if f.scale else "0"
            unit = f'"{f.unit}"' if f.unit else "NULL"
            L.append(f'    {{ {f.off}, {CTYPE[f.type]}, "{name}", "{note}", '
                     f'{1 if f.traced else 0}, {scale}, {unit}, {f.len} }},')
        L.append('};')
        L.append('')
    L.append('const AcxTable g_acx_tables[] = {')
    for n, t in enumerate(tables):
        note = t.live_note.replace('\\', '\\\\').replace('"', '\\"')
        aliases = ",".join(t.aliases)
        L.append(f'    {{ "{t.record}", "{t.title}", {t.stride}, {t.header}, '
                 f'{t.float_block}, f_{n}, '
                 f'(int)(sizeof f_{n} / sizeof f_{n}[0]), '
                 f'{CLIVE[t.live]}, "{note}", '
                 f'{chr(34) + aliases + chr(34) if aliases else "NULL"}, '
                 f'{1 if t.list_view else 0} }},')
    L.append('};')
    L.append('')
    L.append('const int g_acx_table_count = '
             '(int)(sizeof g_acx_tables / sizeof g_acx_tables[0]);')
    out = Path(a.repo) / "generated" / "acx_tables.c"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"wrote {out} ({len(tables)} tables, "
          f"{sum(len(t.fields) for t in tables)} fields)")
    if skipped:
        print("  section tables not emitted (the editor is fixed-stride): "
              + ", ".join(skipped))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list");  p.set_defaults(fn=cmd_list)

    p = sub.add_parser("check"); p.add_argument("game"); p.set_defaults(fn=cmd_check)

    p = sub.add_parser("show")
    p.add_argument("game"); p.add_argument("record")
    p.add_argument("--row", type=int)
    p.add_argument("--notes", action="store_true")
    p.set_defaults(fn=cmd_show)

    p = sub.add_parser("dump")
    p.add_argument("game"); p.add_argument("record"); p.add_argument("out")
    p.set_defaults(fn=cmd_dump)

    p = sub.add_parser("apply")
    p.add_argument("game"); p.add_argument("record")
    p.add_argument("json"); p.add_argument("dest")
    p.set_defaults(fn=cmd_apply)

    p = sub.add_parser("diff")
    p.add_argument("game"); p.add_argument("record"); p.add_argument("other")
    p.set_defaults(fn=cmd_diff)

    p = sub.add_parser("grow")
    p.add_argument("game"); p.add_argument("record")
    p.add_argument("rows", type=int); p.add_argument("dest")
    p.add_argument("--clone", type=int,
                   help="clone this row instead of zeroing the new ones")
    p.set_defaults(fn=cmd_grow)

    p = sub.add_parser("mission")
    p.add_argument("game"); p.add_argument("mission")
    p.set_defaults(fn=cmd_mission)

    p = sub.add_parser("grow-section")
    p.add_argument("game"); p.add_argument("mission"); p.add_argument("record")
    p.add_argument("section", type=int); p.add_argument("rows", type=int)
    p.add_argument("dest"); p.add_argument("--clone", type=int)
    p.set_defaults(fn=cmd_grow_section)

    p = sub.add_parser("script")
    p.add_argument("game"); p.add_argument("mission")
    p.set_defaults(fn=cmd_script)

    p = sub.add_parser("units")
    p.add_argument("game")
    p.add_argument("--mission")
    p.add_argument("--list", action="store_true")
    p.set_defaults(fn=cmd_units)

    p = sub.add_parser("gen-c"); p.add_argument("repo"); p.set_defaults(fn=cmd_gen_c)

    a = ap.parse_args(argv)
    try:
        return a.fn(a) or 0
    except (schema.SchemaError, record.RecordError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
