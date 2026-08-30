"""Turning an edited or imported aircraft into the records that replace it.

One aircraft is four kinds of file, and they refer to each other by position as
well as by name:

    FIG##<lod>.PMD      geometry, bone table, matrix palette, locator table
    FIG##<lod>_#.PDW    the skin
    FIG##<lod>##.ANM    clips -- a node table plus three key sections
    FIG##.MPD           the control-surface mixer

The couplings that matter, all of them established by reading the engine rather
than by pattern-matching the data:

  * an `.ANM` clip binds to bones **by name** (`sub_1F0C70`, `str_casecmp`) and
    each track holds the node's **absolute** parent-relative transform, not a
    delta. So a clip authored against one bind pose does not merely look wrong
    on another -- it *replaces* it, and every animated part snaps to wherever
    the old rig had it;
  * a `.MPD` blend slot names its bones **by index** into the animation node
    array (`Anim_BlendEval` -> `sub_1B5B8C`), and so does a `.PMD` locator's
    first byte. Reorder or renumber the skeleton and the elevator mixer starts
    driving whatever landed at index 2.

Which is why replacing a skeleton is a four-file operation and not a one-file
one, and why this module exists rather than the viewer doing it inline. It
keeps one invariant: **the `.ANM` node table equals the `.PMD` bone table, in
the same order, per level of detail.** The shipped data already works that way
-- `FIG02G.PMD`'s 35 bones are `FIG02G00.ANM`'s 35 nodes, in order -- and
holding on to it is what lets the locator bytes and the `.MPD` ids be remapped
by name and stay correct.

Nothing is written that does not need to be. A mod that only nudges a hardpoint
contains one `.PMD`; the clips and the mixer are only packed when the skeleton
they describe actually changed.
"""

from __future__ import annotations

import re

import numpy as np

from . import acxm
from . import anm as anm_mod
from . import build_anm
from . import build_mpd
from . import build_pdw
from . import build_pmd
from . import convert
from . import pmd as pmd_mod
from . import scene

#: How closely two bind matrices have to agree before retargeting is skipped.
BIND_EPS = 1e-5


class PlanError(Exception):
    pass


class Plan:
    """What a mod will contain, and what it did to get there."""

    def __init__(self, fig: int):
        self.fig = fig
        self.entries: list[acxm.Entry] = []
        self.actions: list[tuple[str, str]] = []      # (record, what happened)
        self.warnings: list[str] = []

    def add(self, entry: acxm.Entry, what: str):
        self.entries.append(entry)
        if not any(r == entry.record for r, _w in self.actions):
            self.actions.append((entry.record, what))

    def add_all(self, archive, record: str, blob: bytes, what: str) -> int:
        """Replace **every** copy of a record, not the one `find` returns first.

        The disc keeps second copies of a lot of things -- an aircraft's clips
        and its control-surface mixer live in `MAIN/SYS/OTHR02.bin` as well as
        in `MAIN/SYS/WEAPON/FIG02.bin`, and the hangar models have a
        smaller-textured twin under `FH02256.bin`. Replacing one and not the
        other is how a mod ends up with a new aircraft flying on its old
        animation: the model has a single copy, the clips do not.
        """
        copies = archive.find_all(record)
        if len(copies) > 1:
            what = f"{what}   ({len(copies)} copies)"
        for e in copies:
            self.add(acxm.Entry(e.region, record, blob), what)
        return len(copies)

    @property
    def records(self) -> list[str]:
        return [e.record for e in self.entries]

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for e in self.entries:
            out[e.record.rpartition(".")[2]] = out.get(
                e.record.rpartition(".")[2], 0) + 1
        return out

    def __repr__(self):
        return (f"<Plan FIG{self.fig:02d} {len(self.entries)} record(s), "
                f"{len(self.warnings)} warning(s)>")


class Edits:
    """Per-level-of-detail overrides from the viewer's editors.

    `bones` is a list of `pmd.Bone`, `locators` a list of `pmd.Locator`, and
    `meshes` `build_pmd` mesh dicts with `joint_names` alongside. Anything left
    out falls back to the stock record.

    `renames` maps an old bone name to its new one, uppercase keys. Everything
    downstream of the bone table is addressed by name -- the clip's node table,
    the mixer's slots, the mount points -- so without it a rename reads as
    "that bone is gone and this other one appeared", and the clip channel, the
    control-surface rule and any socket riding it are all dropped on the floor.
    """

    def __init__(self):
        self.per_lod: dict[str, dict] = {}

    def for_lod(self, lod: str) -> dict:
        return self.per_lod.get(lod.upper(), {})

    def set(self, lod: str, **kw):
        self.per_lod.setdefault(lod.upper(), {}).update(kw)

    def __bool__(self):
        return any(self.per_lod.values())

    def __repr__(self):
        return f"<Edits {sorted(self.per_lod)}>"


# -- skeleton comparison ----------------------------------------------------

def same_skeleton(a, b) -> bool:
    """Same names, same order, same bind pose -- so nothing downstream moves."""
    if len(a) != len(b):
        return False
    for x, y in zip(a, b):
        if x.name.upper() != y.name.upper() or x.parent != y.parent:
            return False
        if np.abs(np.asarray(x.local) - np.asarray(y.local)).max() > BIND_EPS:
            return False
    return True


def _bone_names(bones) -> list[str]:
    return [b.name for b in bones]


def merge_locators(donor_locs, donor_names, gltf_locs, gltf_names,
                   warnings=None):
    """Keep the aircraft's mount points; move the ones the glTF also has.

    A hardpoint's name is not a property of the model, it is the aircraft's
    **weapon loadout**: `WEP12_00` is a rail for whatever sits in row 12 of
    `WPN_PRM.PRM`, and the game looks it up by that name (`sub_1F10E4`). So
    importing another aircraft's mount table takes the loadout with it. Put
    `FIG20`'s table on `FIG11` and `WEP01`, `WEP12` and `WEP13` -- three of
    `FIG11`'s five weapons, its standard missile among them -- have nowhere to
    hang, so they do not appear on the aircraft and cannot be selected.

    Merging by name is what an import actually wants. The aircraft keeps every
    rail it had, and any the imported model also carries move to where that
    model puts them, which is right because the geometry is that model's too.
    A rail the aircraft does not have rides along at the end, where nothing
    looks it up and nothing is harmed.
    """
    by_name = {(loc.name or "").upper(): loc for loc in gltf_locs}
    out, moved, kept = [], [], []
    for loc in donor_locs:
        key = (loc.name or "").upper()
        src = by_name.pop(key, None)
        if src is None:
            out.append(pmd_mod.Locator(len(out), loc.node, loc.name,
                                       loc.position, loc.rotation))
            kept.append(loc.name)
        else:
            # Its node index means an index into the *glTF's* bone table, so
            # carry the name across and let remap_locators resolve it.
            node = loc.node
            if 0 <= src.node < len(gltf_names):
                want = gltf_names[src.node].upper()
                node = next((i for i, n in enumerate(donor_names)
                             if n.upper() == want), loc.node)
            out.append(pmd_mod.Locator(len(out), node, loc.name,
                                       src.position, src.rotation))
            moved.append(loc.name)
    extra = [loc for loc in gltf_locs if (loc.name or "").upper() in by_name]
    for loc in extra:
        out.append(pmd_mod.Locator(len(out), loc.node, loc.name,
                                   loc.position, loc.rotation))
    if warnings is not None:
        if kept:
            warnings.append(
                f"{len(kept)} mount point(s) the imported model does not have "
                f"kept their original position, so the aircraft keeps every "
                f"weapon it can carry: " + ", ".join(kept[:8])
                + (" ..." if len(kept) > 8 else ""))
        if extra:
            warnings.append(
                f"{len(extra)} mount point(s) in the glTF have no counterpart "
                f"on this aircraft and nothing will look them up: "
                + ", ".join(x.name for x in extra[:8]))
    return out, moved, kept


def remap_locators(locators, old_names, new_names, warnings=None):
    """Point each mount at the same *named* node in a new bone table.

    An unchanged table is a no-op down to the byte, which matters: two shipped
    models name a node one past the end of their own bone table, and rebuilding
    those should reproduce them rather than quietly correct them into a change
    that then drags the whole record into the mod.
    """
    if list(old_names) == list(new_names):
        return list(locators)
    where = {}
    for i, n in enumerate(new_names):
        where.setdefault((n or "").upper(), i)
    out = []
    for loc in locators:
        old = loc.node
        name = old_names[old] if 0 <= old < len(old_names) else None
        node = where.get((name or "").upper())
        if node is None:
            node = 0
            if name and warnings is not None:
                warnings.append(
                    f"{loc.name}: no bone called {name!r} here, so it rides "
                    f"the root instead")
        out.append(pmd_mod.Locator(len(out), node, loc.name, loc.position,
                                   loc.rotation))
    return out


# -- animation --------------------------------------------------------------

def retarget_node(node: anm_mod.Node, old_local, new_local):
    """An `.ANM` node's tracks moved from one bind pose onto another.

    A track holds the absolute parent-relative transform, so the motion it
    describes is the delta from the pose it was authored against:

        D          = inv(oldBind) * track          (row-vector order)
        retargeted =     newBind  * D

    which leaves the movement in parent space untouched and puts it back around
    the new rest position. When the two binds agree the tracks come through
    unchanged, quantisation and all.
    """
    old_local = np.asarray(old_local, np.float64)
    new_local = np.asarray(new_local, np.float64)
    if np.abs(old_local - new_local).max() <= BIND_EPS:
        return node.rotation, node.translation, node.scale

    delta = np.linalg.inv(old_local)
    frames = sorted({int(f) for t in (node.rotation, node.translation,
                                      node.scale) for f in t.frames})
    mats = []
    for f in frames:
        track = convert.compose(node.translation.sample(f),
                                node.rotation.sample(f),
                                node.scale.sample(f))
        mats.append(new_local @ delta @ track)
    return build_anm.tracks_from_matrices(frames, mats)


def _is_still(node) -> bool:
    """True when every channel of a node holds one value for the whole clip."""
    for ch in (node.rotation, node.translation, node.scale):
        if ch is None:
            continue
        frames = ch.frames if hasattr(ch, "frames") else ch[0]
        if len(frames) > 1:
            return False
    return True


def _clip_for(record: str, clips, used: set[int], primary: bool = False):
    """Match a glTF animation to an `.ANM` record.

    A name match wins -- that is a round trip, and the author said which record
    they meant. Otherwise an animation authored elsewhere (a Blender action
    called `ArmatureAction`, say) goes to the level of detail's **primary** clip,
    `FIG##<lod>00.ANM`, which is the one `sub_69F34` loads for the aircraft.
    Without that an authored animation matches nothing and is silently ignored,
    which looks exactly like the importer not having read it.
    """
    stem = record.upper().rpartition(".")[0]
    for i, c in enumerate(clips):
        if i in used:
            continue
        nm = c.name.upper().rpartition(".")[0] or c.name.upper()
        if nm == stem or c.name.upper() == record.upper():
            used.add(i)
            return c

    # Then by role. A clip exported from one aircraft carries that aircraft's
    # record name, so transplanting FIG02's model onto FIG11 offers
    # `FIG02P00.ANM` for a record called `FIG11P00.ANM`. They are the same clip
    # of the same level of detail, and refusing the match leaves the control
    # surfaces holding a bind pose while the old aircraft's clip, which has no
    # node for them, is retargeted over the top.
    want = _clip_role(stem)
    if want:
        for i, c in enumerate(clips):
            if i in used:
                continue
            if _clip_role(c.name.upper().rpartition(".")[0]) == want:
                used.add(i)
                return c

    if primary:
        for i, c in enumerate(clips):
            if i not in used and not c.round_trip:
                used.add(i)
                return c
    return None


def _clip_role(stem: str) -> str:
    """`FIG02P00` -> `P00`: which level of detail, and which of its clips.

    What identifies a clip independently of the aircraft it came from.
    """
    m = re.match(r"^FIG\d\d(.+)$", (stem or "").upper())
    return m.group(1) if m else ""


def apply_renames(names, renames):
    """A list of old names with any that were renamed replaced by the new one."""
    if not renames:
        return list(names)
    r = {k.upper(): v for k, v in renames.items()}
    return [r.get((n or "").upper(), n) for n in names]


def rebuild_clip(old: anm_mod.Anm, old_bones, new_bones, imported=None,
                 warnings=None, renames=None) -> bytes:
    """One `.ANM`, re-authored against a new bone table.

    Every bone in the new table gets a node, in table order, because that order
    is what a `.MPD` slot and a locator byte index. Where the clip already had a
    node of that name its tracks are retargeted; where the glTF supplied one it
    wins; and a bone that neither mentions holds its bind pose, which for a
    format that stores absolute transforms is the only way to say "do not move".

    Nodes the clip has and the model does not are kept, after the bones. They
    are real -- `FIG19P00.ANM` drives fifteen nodes against a fourteen-bone
    model, and `FIG19.MPD` addresses the fifteenth -- and putting them past the
    end leaves every bone's index equal to its node index, which is what the
    locator bytes rely on.
    """
    ren = {k.upper(): (v or "").upper() for k, v in (renames or {}).items()}
    old_bind = {ren.get(b.name.upper(), b.name.upper()): b.local
                for b in old_bones}
    by_old = {ren.get(n.name.upper(), n.name.upper()): n for n in old.nodes}
    from_gltf = {}
    if imported is not None:
        from_gltf = {n.name.upper(): n for n in imported.nodes}

    nodes = []
    for bone in new_bones:
        key = bone.name.upper()
        src = from_gltf.get(key)
        if src is not None:
            nodes.append(build_anm.NodeTracks(bone.name, bone.parent,
                                              src.rotation, src.translation,
                                              src.scale))
            continue
        node = by_old.get(key)
        if node is None:
            r, t, s = build_anm.from_matrix(bone.local)
        else:
            # A clip may name nodes the model has no bone for -- `FIG19P00.ANM`
            # has PSO_VP00 and `FIG19P.PMD` does not. Frame 0 is that node's own
            # bind pose, so it stands in for the missing palette entry.
            base = old_bind.get(key)
            if base is None:
                base = convert.compose(node.translation.sample(0),
                                       node.rotation.sample(0),
                                       node.scale.sample(0))
            r, t, s = retarget_node(node, base, bone.local)
        nodes.append(build_anm.NodeTracks(bone.name, bone.parent, r, t, s))

    have = {b.name.upper() for b in new_bones}
    where = {n.name.upper(): i for i, n in enumerate(nodes)}
    extra = [n for n in old.nodes
             if ren.get(n.name.upper(), n.name.upper()) not in have]
    for n in extra:
        where[ren.get(n.name.upper(), n.name.upper())] = len(where)
    for n in extra:
        name = ren.get(n.name.upper(), n.name)
        parent_name = (old.nodes[n.parent].name.upper()
                       if 0 <= n.parent < len(old.nodes) else None)
        parent = where.get(ren.get(parent_name, parent_name), -1) \
            if parent_name else -1
        nodes.append(build_anm.NodeTracks(name, parent, n.rotation,
                                          n.translation, n.scale))

    frames = old.frame_count
    flags = old.flags
    if imported is not None:
        frames = max(frames, imported.frame_count)
        if imported.loop:
            flags |= anm_mod.LOOP_FLAG
    if warnings is not None and imported is not None:
        # Only worth saying when the dropped node actually moved: a clip
        # exported from a detailed model carries a constant channel for every
        # bone, and a coarser model legitimately has nothing to hang them on.
        missing = sorted(n for n, node in from_gltf.items()
                         if n not in {b.name.upper() for b in new_bones}
                         and not _is_still(node))
        if missing:
            warnings.append(
                f"{old.name}: the glTF animates {len(missing)} node(s) this "
                f"skeleton does not have: " + ", ".join(missing[:6]))
    return build_anm.build(nodes, frames, flags=flags)


# -- the planner ------------------------------------------------------------

def resolve_lods(spec: str, available) -> list[str]:
    """`airframe`, `all`, or the letters themselves.

    `airframe` is the default and means every level of detail that is the
    aircraft: `G` is the landing gear and `F` is a one-triangle marker, so
    putting a fuselage in either is not a lower-detail anything, it is a second
    aircraft parked where the wheels go.
    """
    spec = (spec or "airframe").strip()
    if spec.lower() in ("airframe", "plane", "default"):
        want = scene.AIRFRAME_LODS
    elif spec.lower() == "all":
        want = tuple(available)
    else:
        want = tuple(spec.upper())
    return [x for x in available if x in want]


def _lod_of(record: str, fig: int) -> str:
    m = re.match(rf"FIG{fig:02d}([A-Z])", record.upper())
    return m.group(1) if m else ""


def plan(archive, fig: int, imported=None, edits: Edits | None = None, *,
         lods: str = "airframe", colours: str = "all", skeleton: str = "auto",
         animation: str = "auto", sockets: str = "auto",
         geometry: bool = True, texture: bool = True) -> Plan:
    """Work out every record a replacement needs, and build them.

    `imported` is `gltf_import.load`'s `(meshes, texture, info)` or None;
    `edits` carries the viewer's socket and bone changes. The three policy
    arguments each take `auto`, `keep`, or the source to force:

        skeleton   auto | keep | gltf
        animation  auto | keep | gltf | retarget
        sockets    auto | keep | gltf

    `auto` means "change it if something asked for it to change" -- which is why
    editing one hardpoint produces a one-record mod and importing a new rig
    produces eight.
    """
    edits = edits or Edits()
    meshes_in = tex_in = None
    info: dict = {}
    if imported is not None:
        meshes_in, tex_in, info = imported

    available = scene.available_lods(archive, fig)
    if not available:
        raise PlanError(f"FIG{fig:02d} has no model on this disc")
    targets = resolve_lods(lods, available)
    if not targets:
        raise PlanError(f"none of {lods!r} is a level of detail FIG{fig:02d} "
                        f"has ({''.join(available)})")

    p = Plan(fig)
    gltf_bones = info.get("bones")
    gltf_locators = info.get("locators") or []
    gltf_clips = info.get("clips") or []

    # "Does this glTF bring its own rig?" is one question about the aircraft,
    # asked against the level of detail the author was looking at. A file
    # exported from this toolkit answers no -- its bone names are the aircraft's
    # own -- and then every level of detail keeps the skeleton it shipped with,
    # along with its clips. Anything else answers yes, and they all get the new
    # one, because they all get the new mesh and it is weighted to those names.
    first = scene.build_model(archive, f"FIG{fig:02d}{targets[0]}.PMD").source
    use_gltf_skeleton = wants_gltf_skeleton(gltf_bones, first.bones, skeleton)

    primary = targets[0]
    primary_new_names: list[str] = []
    primary_anm_rewritten = False
    mixer_old: list[str] = []

    for lod in targets:
        record = f"FIG{fig:02d}{lod}.PMD"
        entry = archive.find(record)
        if entry is None:
            continue
        donor = scene.build_model(archive, record)
        src = donor.source
        ed = edits.for_lod(lod)

        # -- skeleton
        renames = ed.get("renames") or {}
        old_names = apply_renames(_bone_names(src.bones), renames)
        if ed.get("bones") is not None:
            bones = list(ed["bones"])
        elif use_gltf_skeleton:
            bones = list(gltf_bones)
        else:
            bones = list(src.bones)
        new_names = _bone_names(bones)
        skel_changed = not same_skeleton(src.bones, bones)

        # -- mount points
        # A glTF holds one set of mount points, so it touches one table: the
        # level of detail being worked on. The others keep theirs, which is not
        # tidiness -- `FIG02G.PMD`'s locators are the landing gear's ground
        # contact points, and blanket-applying an airframe's hardpoints over
        # them would take the aircraft's wheels off the runway.
        stock_locs = True
        gltf_names = _bone_names(gltf_bones) if gltf_bones else new_names
        if ed.get("locators") is not None:
            locs, loc_names = list(ed["locators"]), ed.get("locator_names",
                                                           new_names)
            stock_locs = False
        elif gltf_locators and lod == primary and sockets == "gltf":
            # Asked for outright: the glTF's table, names and all.
            locs, loc_names = list(gltf_locators), gltf_names
            stock_locs = False
        elif gltf_locators and lod == primary and sockets == "auto":
            locs, _moved, _kept = merge_locators(
                src.locators, old_names, gltf_locators, gltf_names, p.warnings)
            loc_names = old_names
            stock_locs = False
        else:
            locs, loc_names = list(src.locators), old_names
        locs = remap_locators(locs, loc_names, new_names, p.warnings)
        stock_locs = stock_locs and not _locators_differ(src.locators, locs)

        # -- geometry
        if meshes_in is not None and geometry:
            meshes, joint_names = meshes_in, info.get("joint_names")
        else:
            meshes, joint_names = build_pmd.meshes_from(donor), old_names

        changed = (skel_changed
                   or meshes_in is not None and geometry
                   or ed.get("meshes") is not None
                   or _locators_differ(src.locators, locs))
        if ed.get("meshes") is not None:
            meshes = ed["meshes"]
            joint_names = ed.get("joint_names", old_names)
        if not changed:
            continue

        try:
            blob = build_pmd.build(src, meshes,
                                   locators=None if stock_locs else locs,
                                   bones=bones if skel_changed else None,
                                   joint_names=joint_names,
                                   warnings=p.warnings)
        except build_pmd.BuildError as e:
            raise PlanError(f"{record}: {e}") from None
        what = ", ".join(filter(None, [
            "geometry" if (meshes_in is not None and geometry)
            or ed.get("meshes") is not None else "",
            f"{len(bones)} bones" if skel_changed else "",
            f"{len(locs)} mount points"
            if _locators_differ(src.locators, locs) else ""]))
        p.add_all(archive, record, blob, what or "rebuilt")

        if lod == primary:
            primary_new_names = new_names

        # -- clips
        if animation == "keep":
            if skel_changed:
                p.warnings.append(
                    f"FIG{fig:02d}{lod}: the skeleton changed but the clips "
                    f"were kept, so anything the clips drive will snap back to "
                    f"the old rest pose")
            continue
        if animation == "auto" and not skel_changed and not gltf_clips:
            continue
        used: set[int] = set()
        seen: set[str] = set()
        for e in archive.glob("ANM", prefix=f"FIG{fig:02d}"):
            # A record with two copies comes round twice; both get replaced,
            # but the clip is only rebuilt once.
            if _lod_of(e.name, fig) != lod or e.name.upper() in seen:
                continue
            seen.add(e.name.upper())
            try:
                old = anm_mod.parse(archive.read(e), e.name)
            except ValueError:
                continue
            clip = None if animation == "retarget" else _clip_for(
                e.name, gltf_clips, used,
                primary=e.name.upper() == f"FIG{fig:02d}{lod}00.ANM")
            if clip is not None and animation == "auto" and clip.round_trip:
                # A clip exported from one level of detail and re-imported
                # covers the bones *that* model has. Letting it overwrite a
                # record for a model with more of them would silently drop the
                # difference -- `FIG02H00.ANM` drives 28 nodes and a clip that
                # came out of `FIG02P` knows 13 of them. So a round trip only
                # wins when it covers as much of this skeleton as the record
                # does. An *authored* animation is never held to that: the
                # author meant it.
                have = {b.name.upper() for b in bones}
                mine = len({n.name.upper() for n in clip.nodes} & have)
                theirs = len({n.name.upper() for n in old.nodes} & have)
                if mine < theirs:
                    clip = None
            if clip is None and not skel_changed and animation == "auto":
                continue
            try:
                blob = rebuild_clip(old, src.bones, bones, clip, p.warnings,
                                    renames)
            except build_anm.BuildError as ex:
                raise PlanError(f"{e.name}: {ex}") from None
            if blob == archive.read(e):
                continue
            p.add_all(archive, e.name, blob,
                      "from the glTF" if clip is not None else "retargeted")
            if lod == primary and not primary_anm_rewritten:
                # `FIG##P00.ANM` is the one the mixer was numbered against.
                primary_anm_rewritten = True
                mixer_old = apply_renames([n.name for n in old.nodes], renames)

    # -- the control-surface mixer, which indexes the primary clip's nodes.
    #
    # It has to be reconsidered whenever the bones it addresses have moved,
    # which is not the same question as whether the clips were rewritten in
    # this pass: a transplant can change the skeleton and leave the clips
    # alone, and the mixer waiting on the target names bones that model never
    # had. So when the clip rewrite did not settle the old node order, take it
    # from the record the mixer was authored against.
    if not primary_anm_rewritten and primary_new_names:
        pe = archive.find(f"FIG{fig:02d}{primary}00.ANM")
        if pe is not None:
            try:
                mixer_old = [n.name
                             for n in anm_mod.parse(archive.read(pe), pe.name).nodes]
            except ValueError:
                mixer_old = []

    if mixer_old and mixer_old != primary_new_names:
        e = archive.find(f"FIG{fig:02d}.MPD")
        if e is not None:
            # A model that brought its own mixer uses that instead of this
            # aircraft's. Its rules name the bones the model actually has,
            # where this aircraft's name bones it may never have had.
            on_disc = archive.read(e)
            carried = info.get("mpd")
            if carried:
                data = carried
                mixer_old = list(info.get("mpd_nodes") or mixer_old)
            else:
                data = on_disc
            try:
                blob, lost = build_mpd.remap(data, mixer_old,
                                             primary_new_names)
            except build_mpd.BuildError as ex:
                raise PlanError(f"FIG{fig:02d}.MPD: {ex}") from None
            # Against what the game currently has, not against what went in:
            # a carried mixer that needs no remapping still has to replace the
            # one waiting there, which was authored for another aircraft.
            if blob != on_disc:
                p.add_all(archive, e.name, blob,
                          "carried with the model" if carried
                          else "node ids remapped")
            if lost:
                p.warnings.append(
                    f"FIG{fig:02d}.MPD: {len(lost)} control-surface rule(s) "
                    f"lost their bone and will not move: "
                    + ", ".join(sorted(set(lost))[:8]))

    # -- the skin
    if tex_in is not None and texture:
        rgba, w, h = tex_in
        pdw_blob = build_pdw.build([(rgba, w, h)])
        for lod in targets:
            cols = scene.available_colours(archive, fig, lod)
            for c in (cols if colours == "all" else [0]):
                nm = f"FIG{fig:02d}{lod}_{c}.PDW"
                p.add_all(archive, nm, pdw_blob, f"{w}x{h}")

    if not p.entries:
        raise PlanError("nothing to replace -- no import, and no edits that "
                        "differ from the stock aircraft")
    seen: set[str] = set()
    p.warnings = [w for w in p.warnings
                  if not (w in seen or seen.add(w))]
    return p


def control_bones(donor_src, blend, clip=None) -> list[str]:
    """The donor bone names the `.MPD` mixer drives, in slot order."""
    if blend is None:
        return []
    names = ([n.name for n in clip.nodes] if clip is not None
             else [b.name for b in donor_src.bones])
    out = []
    for s in blend.slots:
        for i in s.nodes:
            if i < len(names) and names[i] not in out:
                out.append(names[i])
    return out


def propose_bone_map(donor_src, new_bones, wanted) -> dict[str, str]:
    """Guess which bone of a new rig should take each of the donor's names.

    A rig imported from somewhere else calls its elevators `ELVL`/`ELVR` where
    this aircraft calls them `ELV`, its flaps `LWG1` where this one says `LFL1`.
    Everything downstream binds by name, so the whole control-surface table
    goes quiet -- and the fix is a rename, which the bone editor already does.
    This proposes the renames.

    The proposal is geometric, because the names are not comparable but the
    positions are: a left flap is out on the port wing on any aircraft. Both
    skeletons are normalised by their own bounding box first, so a larger
    airframe does not throw it off, and a candidate has to be on the same side
    of the centreline -- getting left and right the wrong way round is worse
    than proposing nothing.

    Returns `{new bone name: donor name}` for the caller to review. It is a
    proposal, not an answer.
    """
    dbones = donor_src.bones
    dworld = donor_src.world_bind()
    nworld = []
    for b in new_bones:
        m = np.asarray(b.local, np.float64)
        nworld.append(m if b.parent < 0 else m @ nworld[b.parent])

    def norm(points):
        p = np.asarray(points, np.float64)
        span = np.abs(p).max() or 1.0
        return p / span

    dpos = norm([w[3, :3] for w in dworld])
    npos = norm([w[3, :3] for w in nworld])
    taken: set[int] = set()
    out: dict[str, str] = {}
    have = {b.name.upper() for b in new_bones}
    for name in wanted:
        if name.upper() in have:
            continue                      # already right, nothing to rename
        d = next((b for b in dbones if b.name.upper() == name.upper()), None)
        if d is None:
            continue
        target = dpos[d.index]
        best, best_d = None, 1e9
        for j, b in enumerate(new_bones):
            if j in taken or b.parent < 0:
                continue
            if np.sign(npos[j][0]) != np.sign(target[0]) \
                    and abs(target[0]) > 0.05:
                continue                  # port stays port
            dist = float(np.linalg.norm(npos[j] - target))
            if dist < best_d:
                best, best_d = j, dist
        if best is not None and best_d < 0.75:
            taken.add(best)
            out[new_bones[best].name] = d.name
    return out


def wants_gltf_skeleton(gltf_bones, donor_bones, policy: str = "auto") -> bool:
    """The one decision that turns a mesh swap into a rig swap.

    Exposed so a preview can show what the mod will actually contain rather
    than something close to it.
    """
    if not gltf_bones or policy == "keep":
        return False
    if policy == "gltf":
        return True
    return not _is_subset(gltf_bones, donor_bones)


def _is_subset(bones, donor_bones) -> bool:
    have = {b.name.upper() for b in donor_bones}
    return all(b.name.upper() in have for b in bones)


def _locators_differ(a, b) -> bool:
    if len(a) != len(b):
        return True
    for x, y in zip(a, b):
        if (x.name != y.name or x.node != y.node
                or np.abs(np.asarray(x.position) - y.position).max() > 1e-6
                or np.abs(np.asarray(x.rotation) - y.rotation).max() > 1e-6):
            return True
    return False


def write(path, plan_: Plan, info: dict | None = None) -> None:
    """The plan as a `.acxm`."""
    meta = dict(info or {})
    meta.setdefault("target", f"FIG{plan_.fig:02d}")
    meta.setdefault("records", [f"{r}: {w}" for r, w in plan_.actions])
    meta.setdefault("tool", "acxmodel")
    acxm.write(path, plan_.entries, meta)
