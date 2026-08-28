"""Command line for acxmodel.

    python -m acxmodel list      game
    python -m acxmodel info      game FIG02
    python -m acxmodel export    game FIG02 out/f22.glb
    python -m acxmodel export    game --all out/
    python -m acxmodel texture   game FIG02P_0.PDW out/
    python -m acxmodel selftest  game

`game` is an extracted tree -- either the directory holding `cdi/`, or `cdi/`
itself. Make one with `tools/isoextract.py` then `tools/cdiextract.py`.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .archive import Archive
from . import pdw as pdw_mod
from . import pmd as pmd_mod
from . import scene

__all__ = ["main"]


def _target(archive, name: str):
    """Accept `FIG02`, `2`, `FIG02P`, or a bare `.PMD` record name."""
    if name.upper().endswith(".PMD"):
        return scene.build_model(archive, name.upper())
    n = name.upper().removeprefix("FIG")
    lod = None
    if n and not n[-1].isdigit():
        lod, n = n[-1], n[:-1]
    try:
        return scene.load_aircraft(archive, int(n), lod).model
    except ValueError:
        raise SystemExit(f"cannot parse {name!r} as an aircraft or a .PMD name")


def cmd_list(a):
    ar = Archive(a.game)
    rows = scene.roster(ar, a.lang)
    print(f"{'':5s} {'name':16s} {'description':28s} lods   colours")
    for i, short, long in rows:
        lods = "".join(scene.available_lods(ar, i))
        cols = "".join(str(c) for c in scene.available_colours(ar, i, lods[0]))
        print(f"FIG{i:02d} {short:16s} {long:28s} {lods:6s} {cols}")
    print(f"\n{len(rows)} aircraft")


def cmd_info(a):
    ar = Archive(a.game)
    m = _target(ar, a.name)
    lo, hi = m.bounds()
    print(m)
    print(f"  bounding sphere   r={m.radius:.4f} at {m.source.sphere_centre}")
    print(f"  bounds            {lo.round(2)} .. {hi.round(2)}")
    print(f"  geometry          {m.vertex_count()} vertices, "
          f"{m.triangle_count()} triangles")
    print(f"  texture           {m.texture_name or '(none)'}"
          + (f" -- {len(m.texture)} sub-image(s): "
             + ", ".join(f"{s.width}x{s.height}"
                         f"{'T4' if s.fmt == pdw_mod.T4 else 'T8'}"
                         for s in m.texture.images) if m.texture else ""))
    print("  bones")
    for b in m.bones:
        kids = [c.name for c in m.bones if c.parent == b.index]
        print(f"    {b.index:2d} {b.name:12s} parent="
              f"{m.bones[b.parent].name if b.parent >= 0 else '-':10s}"
              + (f" children={','.join(kids)}" if kids else ""))
    print("  materials")
    seen = {}
    for sm in m.meshes:
        seen.setdefault(sm.material.name(), [0, 0])
        seen[sm.material.name()][0] += len(sm.positions)
        seen[sm.material.name()][1] += len(sm.indices)
    for k, (v, t) in sorted(seen.items()):
        print(f"    {k:34s} {v:6d} verts {t:6d} tris")
    print("  sockets")
    for s in m.sockets:
        p = s.matrix[3, :3].round(3)
        print(f"    {s.name:12s} on {m.bones[s.bone].name:10s} (node {s.bone:2d}) {p}")
    if m.clips:
        print("  animation")
        for c in m.clips:
            print(f"    {c.name:16s} {c.frame_count:5d} frames "
                  f"({c.duration:6.2f}s)  {len(c.channels)} bones"
                  + (" loop" if c.loops else "")
                  + (f"  {len(c.unmatched)} nodes with no bone"
                     if c.unmatched else ""))
    _print_surfaces(m)


def _print_surfaces(m):
    """What the `.MPD` mixer drives, against this model's skeleton.

    The thing to print when a replacement flies but nothing on it moves. A
    control surface deflects because a mixer slot names an animation node, seeks
    the clip to the frame the stick position picks, and the clip's track for
    that node moves it -- three steps, all keyed on the bone's name. Lose the
    name and the part is welded to the fuselage with the geometry perfectly
    intact, which is a hard thing to diagnose by looking at it.
    """
    blend = getattr(m, "blend", None)
    if blend is None:
        return
    src = next((c for c in m.clips if c.source is not None), None)
    node_names = ([n.name for n in src.source.nodes] if src is not None
                  else [b.name for b in m.bones])
    by_name = {b.name.upper(): b.index for b in m.bones}
    census = m.weight_census()
    print("  control surfaces")
    print(f"    {'bones':24s} {'driven by':22s} {'verts':>6s}  state")
    working = 0
    for s in blend.slots:
        named = [node_names[i] if i < len(node_names) else f"node{i}"
                 for i in s.nodes]
        here = [n for n in named if n.upper() in by_name]
        keyed = [n for n in here
                 if any(len(getattr(c.channels[by_name[n.upper()]], a).frames) > 1
                        for c in m.clips if by_name[n.upper()] in c.channels
                        for a in ("rotation", "translation", "scale"))]
        verts = sum(census.get(by_name[n.upper()], 0) for n in here)
        inputs = ", ".join(sorted({t.input_name for t in s.terms
                                   if t.input_name != "zero"}))
        if not named:
            # The remap emptied the slot, which is how a rule is retired: the
            # engine's `if (!n) continue` skips it.
            print(f"    {'(rule dropped)':24s} {inputs:22s} {0:6d}  "
                  f"no bone of that name survived -- this part cannot move")
            continue
        if not here:
            state = "NO BONE OF THAT NAME -- this part cannot move"
        elif not keyed:
            state = "the clip never moves this bone"
        elif not verts:
            state = "MOVES, BUT NOTHING IS SKINNED TO IT -- nothing will look"\
                    " like it moved"
        else:
            state = "moves"
            working += 1
        print(f"    {', '.join(named):24s} {inputs:22s} {verts:6d}  {state}")
    print(f"    {working} of {len(blend.slots)} rules will visibly move something")

    idle = [b.name for b in m.bones if not census.get(b.index)]
    if idle:
        print(f"    {len(idle)} bone(s) with no geometry weighted to them: "
              + ", ".join(idle[:10]) + (" ..." if len(idle) > 10 else ""))


def cmd_export(a):
    ar = Archive(a.game)
    from .export import write_glb, write_gltf, write_obj
    out = Path(a.out)
    scale = a.scale
    if a.metres:
        from .convert import METRES_PER_UNIT
        scale = METRES_PER_UNIT

    if a.all:
        out.mkdir(parents=True, exist_ok=True)
        n = 0
        for i, short, _long in scene.roster(ar, a.lang):
            craft = scene.load_aircraft(ar, i, a.lod, a.colour)
            stem = f"FIG{i:02d}" + (f"_{short.replace('/', '-')}" if short else "")
            _write(craft.model, out / stem, a.format, scale, a)
            print(f"  {stem}")
            n += 1
        print(f"{n} aircraft -> {out}")
        return

    m = _target(ar, a.name)
    if out.is_dir() or a.format != "glb" and not out.suffix:
        out.mkdir(parents=True, exist_ok=True)
        out = out / m.name.rpartition(".")[0]
    _write(m, out, a.format, scale, a)
    print(f"{m.name} -> {out}")


def _write(model, stem: Path, fmt: str, scale: float, a):
    from .export import write_glb, write_gltf, write_obj
    stem.parent.mkdir(parents=True, exist_ok=True)
    kw = dict(scale=scale, interpolation=a.interpolation,
              include_conditional=not a.no_conditional)
    if fmt == "glb":
        write_glb(model, stem.with_suffix(".glb"), **kw)
    elif fmt == "gltf":
        write_gltf(model, stem.with_suffix(".gltf"), **kw)
    else:
        write_obj(model, stem.with_suffix(".obj"), scale=scale)


def cmd_texture(a):
    ar = Archive(a.game)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    names = [a.name] if a.name else [e.name for e in ar.glob("PDW")]
    n = 0
    for nm in names:
        p = pdw_mod.parse(ar.get(nm), nm)
        for sub in p.images:
            stem = nm.rpartition(".")[0]
            f = out / (f"{stem}.png" if len(p) == 1 else f"{stem}_{sub.index}.png")
            pdw_mod.write_png(f, sub.width, sub.height, sub.rgba())
            n += 1
    print(f"{n} image(s) -> {out}")


def cmd_pack(a):
    """glTF in, .acxm out."""
    from . import gltf_import, replace
    # Author against the aircraft as it shipped, never against a tree that
    # already has a mod on it -- otherwise the second pass inherits the first
    # one's renamed bones and missing hardpoints and calls them stock.
    ar = Archive(a.game, stock=True)
    if ar.modded:
        print(f"note: {len(ar.modded)} region(s) in this tree have a mod "
              f"applied; reading the originals from mods/.originals instead")

    n = a.aircraft.upper().removeprefix("FIG")
    try:
        fig = int(n)
    except ValueError:
        raise SystemExit(f"cannot parse {a.aircraft!r} as an aircraft number")

    lods = scene.available_lods(ar, fig)
    if not lods:
        raise SystemExit(f"FIG{fig:02d} has no model on this disc")
    targets = replace.resolve_lods(a.lods, lods)
    if not targets:
        raise SystemExit(f"none of {a.lods!r} is a LOD FIG{fig:02d} has "
                         f"({''.join(lods)})")
    first = targets[0]
    skipped = [x for x in lods if x not in targets]
    print(f"levels of detail: {', '.join(targets)}"
          + (f"   (leaving {', '.join(skipped)} alone)" if skipped else ""))
    for x in targets:
        print(f"    {x} -- {scene.LOD_ROLES.get(x, '')}")

    donor = scene.build_model(ar, f"FIG{fig:02d}{first}.PMD")
    imported = gltf_import.load(a.gltf, donor.source, scale=a.scale, fit=a.fit)
    meshes, tex, info = imported

    tri = sum(len(m["indices"]) for m in meshes)
    print(f"{Path(a.gltf).name}: {tri:,} triangles, "
          f"{sum(len(m['positions']) for m in meshes):,} vertices"
          + (f", scaled x{info['scale']:.4f}" if info["scale"] != 1.0 else ""))
    if info.get("bones"):
        print(f"  {len(info['bones'])} bone(s), {len(info['locators'])} mount "
              f"point(s), {len(info['clips'])} animation(s) in the file")
    if info["unmatched_bones"]:
        print(f"  note: {len(info['unmatched_bones'])} bone(s) in the glTF have "
              f"no counterpart in FIG{fig:02d}: "
              + ", ".join(info["unmatched_bones"][:8])
              + (" ..." if len(info["unmatched_bones"]) > 8 else ""))

    edits = replace.Edits()
    if a.match_surfaces and info.get("bones"):
        from . import anm as anm_mod
        from . import mpd as mpd_mod
        clip = None
        e = ar.find(f"FIG{fig:02d}{first}00.ANM")
        if e is not None:
            try:
                clip = anm_mod.parse(ar.read(e), e.name)
            except ValueError:
                clip = None
        # `build_model` reads geometry; the mixer is a separate record.
        try:
            blend = mpd_mod.parse(ar.get(f"FIG{fig:02d}.MPD"), "")
        except (KeyError, ValueError):
            blend = None
        wanted = replace.control_bones(donor.source, blend, clip)
        proposal = replace.propose_bone_map(donor.source, info["bones"], wanted)
        if proposal:
            renamed = [pmd_mod.Bone(b.index, b.parent,
                                    proposal.get(b.name, b.name),
                                    b.local, b.inverse_bind)
                       for b in info["bones"]]
            edits.set(first, bones=renamed)
            # The mesh names the bone each weight belongs to, and `build_pmd`
            # resolves those names against the skeleton it writes. Rename the
            # bones and leave this alone and every vertex falls back to the
            # body: the parts sit right, move nowhere, and nothing complains.
            info["joint_names"] = [proposal.get(n, n)
                                   for n in info.get("joint_names") or []]
            info["locators"] = [
                pmd_mod.Locator(x.index, x.node, x.name, x.position, x.rotation)
                for x in info.get("locators") or []]
            print(f"  matched {len(proposal)} bone(s) to this aircraft's "
                  f"control-surface names:")
            for new, old in sorted(proposal.items()):
                print(f"      {new:12s} -> {old}")

    try:
        plan = replace.plan(ar, fig, None if a.no_geometry else imported, edits,
                            lods=a.lods, colours=a.colours,
                            skeleton=a.skeleton, animation=a.animation,
                            sockets=a.sockets, texture=not a.no_texture)
    except replace.PlanError as e:
        raise SystemExit(f"error: {e}")

    for record, what in plan.actions:
        size = next(len(x.payload) for x in plan.entries if x.record == record)
        print(f"  {record:16s} {size:9,} bytes   {what}")
    for w in plan.warnings:
        print(f"  ! {w}")
    _warn_unskinned(ar, fig, plan)

    replace.write(a.out, plan, {
        "name": a.name or Path(a.gltf).stem,
        "author": a.author or "",
        "description": a.description or "",
        "aircraft": dict((i, s) for i, s, _l in scene.roster(ar)).get(fig, ""),
        "source": Path(a.gltf).name,
        "triangles": tri})
    total = Path(a.out).stat().st_size
    print(f"\n{a.out}  ({total:,} bytes, {len(plan.entries)} record(s))")
    print("Drop it in game/mods/ and run the game.")
    return 0


def _warn_unskinned(ar, fig, plan):
    """The failure that looks like nothing at all until the aircraft is in the air.

    A replacement can have the right skeleton, the right clips and an intact
    mixer, and still be completely rigid, because every vertex ended up weighted
    to the body. The bones move; the mesh does not follow them. Nothing about
    the model, the clip or the `.MPD` is wrong, so nothing complains -- which is
    why this checks the finished record rather than the inputs.
    """
    from . import mpd as mpd_mod
    from . import pmd as pmd_mod
    blob = next((e.payload for e in plan.entries
                 if e.record == f"FIG{fig:02d}P.PMD"), None)
    if blob is None:
        return
    m = scene.Model("packed", pmd_mod.parse(blob, "packed"))
    for b in m.source.batches:
        sm = scene._flatten(b)
        if sm is not None:
            m.meshes.append(sm)
    try:
        blend = mpd_mod.parse(ar.get(f"FIG{fig:02d}.MPD"), "")
    except (KeyError, ValueError):
        return
    names = [b.name for b in m.bones]
    driven = {names[i].upper() for s in blend.slots for i in s.nodes
              if i < len(names)}
    census = m.weight_census()

    # Only worth saying when geometry was *lost*. Some driven bones carry none
    # in the shipped model either -- `ABEFF` is the F-22's afterburner effect
    # anchor -- and warning about those trains the reader to ignore the warning.
    bare = set()
    try:
        stock = scene.build_model(ar, f"FIG{fig:02d}P.PMD")
        sc = stock.weight_census()
        bare = {b.name.upper() for b in stock.bones if not sc.get(b.index)}
    except (KeyError, ValueError):
        pass

    stuck = [b.name for b in m.bones
             if b.name.upper() in driven and not census.get(b.index)
             and b.name.upper() not in bare]
    if stuck:
        print(f"  ! {len(stuck)} of the bones the control-surface mixer drives "
              f"have no vertices weighted to them:")
        print("      " + ", ".join(stuck[:12])
              + (" ..." if len(stuck) > 12 else ""))
        print("    Those bones will move in game and the mesh will not follow, "
              "so the")
        print("    aircraft will look completely rigid. Weight the flaps, "
              "elevators and")
        print("    rudders to bones of these names and pack again.")


def cmd_check(a):
    """Will this `.acxm` actually work? Assemble it without installing it.

    A mod is a handful of records that only mean anything together, and every
    way one can be wrong is quiet: the aircraft flies, and a hardpoint has no
    rail, or a mixer rule names a bone that is not there, or a bone moves with
    nothing skinned to it. So build the model the way the game would -- the
    mod's records where it has them, the archive's where it does not -- and
    report on the result rather than on the inputs.
    """
    from . import acxm, anm as anm_mod, mpd as mpd_mod
    ar = Archive(a.game, stock=True)
    mod = acxm.read(a.file)
    have = {e.record.upper(): e.payload for e in mod.entries}
    print(f"{Path(a.file).name}: {mod.name}"
          + (f" by {mod.author}" if mod.author else ""))
    print(f"  {len(mod.entries)} record(s), "
          f"{len(set(e.record for e in mod.entries))} distinct")

    target = str(mod.info.get("target") or "")
    try:
        fig = int(target.upper().removeprefix("FIG"))
    except ValueError:
        print("  (no aircraft named in the metadata; nothing further to check)")
        return 0

    lods = scene.available_lods(ar, fig)
    for lod in lods:
        rec = f"FIG{fig:02d}{lod}.PMD"
        if rec.upper() not in have:
            continue
        m = scene.Model(rec, pmd_mod.parse(have[rec.upper()], rec))
        for b in m.source.batches:
            sm = scene._flatten(b)
            if sm is not None:
                m.meshes.append(sm)
        m.sockets += scene.sockets_from(m.source)
        for e in ar.glob("ANM", prefix=f"FIG{fig:02d}"):
            if not e.name.upper().startswith(f"FIG{fig:02d}{lod}"):
                continue
            blob = have.get(e.name.upper()) or ar.read(e)
            try:
                m.clips.append(scene.bind_clip(m, anm_mod.parse(blob, e.name),
                                               e.name))
            except ValueError:
                pass
        blob = have.get(f"FIG{fig:02d}.MPD")
        if blob is None:
            try:
                blob = ar.get(f"FIG{fig:02d}.MPD")
            except KeyError:
                blob = None
        if blob is not None:
            try:
                m.blend = mpd_mod.parse(blob, "")
            except ValueError:
                pass

        print(f"\n  FIG{fig:02d}{lod}: {m.triangle_count()} triangles, "
              f"{len(m.bones)} bones, {len(m.sockets)} mount points")
        if lod == lods[0]:
            _check_mounts(ar, fig, lod, m)
        _print_surfaces(m)
    return 0


def _check_mounts(ar, fig, lod, m):
    """Every hardpoint the aircraft shipped with, still there or not.

    A mount's name *is* the weapon: `WEP12_00` is a rail for row 12 of
    `WPN_PRM.PRM`, found by name (`sub_1F10E4`). Lose the name and that
    weapon has nowhere to hang, so it does not appear on the aircraft and
    cannot be selected -- with nothing at all to say why.
    """
    try:
        stock = pmd_mod.parse(ar.get(f"FIG{fig:02d}{lod}.PMD"), "")
    except (KeyError, ValueError):
        return
    now = {s.name.upper() for s in m.sockets}
    lost = [x.name for x in stock.locators if x.name.upper() not in now]
    if lost:
        weapons = sorted({x.split("_")[0] for x in lost if x.startswith("WEP")})
        print(f"    {len(lost)} mount point(s) the stock aircraft had are gone: "
              + ", ".join(lost[:10]) + (" ..." if len(lost) > 10 else ""))
        if weapons:
            print(f"      {', '.join(weapons)} will not appear on the aircraft "
                  f"and cannot be used.")
    else:
        print(f"    all {len(stock.locators)} of the stock mount points are "
              f"present")


def cmd_selftest(a):
    from . import selftest
    return selftest.main([a.game] + ([str(a.limit)] if a.limit else []))


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="acxmodel", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("game", help="an extracted game/ or game/cdi tree")
        p.add_argument("--lang", default="EN", help="language for names (default EN)")

    p = sub.add_parser("list", help="every aircraft on the disc")
    common(p)
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("info", help="bones, materials, sockets, clips")
    common(p)
    p.add_argument("name", help="FIG02, 2, FIG02H, or SEA00A0.PMD")
    p.set_defaults(fn=cmd_info)

    p = sub.add_parser("export", help="write glTF / OBJ")
    common(p)
    p.add_argument("name", nargs="?", help="what to export")
    p.add_argument("out", help="output file, or a directory with --all")
    p.add_argument("--all", action="store_true", help="every aircraft")
    p.add_argument("--format", choices=("glb", "gltf", "obj"), default="glb")
    p.add_argument("--lod", help="P, H, K, A ... (default: the first present)")
    p.add_argument("--colour", "--color", type=int, default=0)
    p.add_argument("--scale", type=float, default=1.0,
                   help="multiply positions (default 1: raw model units)")
    p.add_argument("--metres", action="store_true",
                   help="scale to metres (0.2 m per model unit, measured)")
    p.add_argument("--interpolation", choices=("LINEAR", "STEP"), default="LINEAR")
    p.add_argument("--no-conditional", action="store_true",
                   help="drop gear and damage batches (flag 0x400)")
    p.set_defaults(fn=cmd_export)

    p = sub.add_parser("texture", help="dump .PDW sub-images as PNG")
    common(p)
    p.add_argument("name", nargs="?", help="a .PDW record; omit for all of them")
    p.add_argument("out")
    p.set_defaults(fn=cmd_texture)

    p = sub.add_parser("pack", help="glTF -> a .acxm model replacement")
    common(p)
    p.add_argument("aircraft", help="which aircraft to replace, e.g. FIG02")
    p.add_argument("gltf", help="the .glb or .gltf to put in its place")
    p.add_argument("out", help="the .acxm to write")
    p.add_argument("--lods", default="airframe",
                   help="which levels of detail to replace: 'airframe' "
                        "(default) is P H K A, every set that is the aircraft "
                        "itself, so it does not pop back to stock at distance "
                        "or in the hangar; 'all' adds G (the landing gear) and "
                        "F (a one-triangle marker), which are different objects "
                        "and rarely what you want; or name the letters, e.g. P "
                        "or PH")
    p.add_argument("--colours", "--colors", default="all",
                   help="'all' replaces every colour variant, '0' just the first")
    p.add_argument("--scale", type=float, default=1.0)
    p.add_argument("--fit", action="store_true",
                   help="scale so the model matches the original's bounding sphere")
    p.add_argument("--skeleton", choices=("auto", "keep", "gltf"),
                   default="auto",
                   help="auto: take the glTF's bones only when they are not "
                        "the aircraft's own; keep: never touch the bone table")
    p.add_argument("--animation", choices=("auto", "keep", "gltf", "retarget"),
                   default="auto",
                   help="auto: rewrite the clips when the skeleton moved or "
                        "the glTF brings a fuller one; gltf: always use the "
                        "glTF's; retarget: rebase the aircraft's own onto the "
                        "new rest pose")
    p.add_argument("--sockets", choices=("auto", "keep", "gltf"),
                   default="auto",
                   help="auto: keep the aircraft's mount points and move the "
                        "ones the glTF also has, so it keeps every weapon it "
                        "can carry; gltf: take the glTF's table outright, "
                        "loadout and all")
    p.add_argument("--match-surfaces", action="store_true",
                   help="rename the imported rig's bones to this aircraft's "
                        "control-surface names, guessing from where they sit, "
                        "so the .MPD mixer keeps working")
    p.add_argument("--no-geometry", action="store_true",
                   help="keep the stock mesh; take only the rig, mounts and "
                        "animation from the glTF")
    p.add_argument("--no-texture", action="store_true",
                   help="keep the stock skin, replace geometry only")
    p.add_argument("--name")
    p.add_argument("--author")
    p.add_argument("--description")
    p.set_defaults(fn=cmd_pack)

    p = sub.add_parser("check", help="will this .acxm work? assemble it and say")
    common(p)
    p.add_argument("file", help="the .acxm to inspect")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("selftest", help="run every gate over the whole disc")
    common(p)
    p.add_argument("--limit", type=int, help="only the first N aircraft for G8")
    p.set_defaults(fn=cmd_selftest)

    a = ap.parse_args(argv)
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
