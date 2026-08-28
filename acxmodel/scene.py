"""Assembly: turn a `.PMD` + `.PDW` + `.ANM` triple into something exportable.

The triple is not an invention of this tool -- it is what the engine loads.
`sub_69F34` (`0x69f34`) builds all four names for an aircraft:

    fig%02d<lod>.PMD      geometry, lod in P H K A ...
    fig%02d<lod>_%d.PDW   skin, %d the colour variant
    fig%02d<lod>00.ANM    animation
    fig%02d.MPD           part descriptors

and hands the first three to `sub_1B35F8` (`0x1b35f8`), which stores the model
resource id at `obj+168` and the texture id at `obj+170`. A `.DMO` `ACTOR` line
declares exactly the same three files for a cutscene actor.

Two facts this module relies on, both established against the shipped data
rather than assumed:

  * a bone's `local` matrix is **parent-relative**. Accumulating it down the
    chain and inverting reproduces the stored inverse bind for 3,516 of 3,516
    bones to within 7.3e-5.
  * an `.ANM` track holds the bone's **absolute local transform**, not a delta.
    Frame 0 of `FIG02P00.ANM` reproduces `FIG02P.PMD`'s bind pose exactly, bone
    for bone, in translation and rotation. So a clip's channels drive the local
    TRS directly and the rest pose is frame 0.
"""

from __future__ import annotations

import numpy as np

from . import anm as anm_mod
from . import mpd as mpd_mod
from . import pdw as pdw_mod
from . import pmd as pmd_mod
from . import prm

# `sub_69F34` loads 'p'; `Res_LinkModelTexByPrefix` chains the rest by prefix,
# and the DMO scripts name the 'A' set for cutscene actors.
LOD_SUFFIXES = ("P", "H", "K", "A", "G", "F")

#: What each letter turns out to be, measured across all 41 aircraft: the
#: median triangle count, bone count and mount-point count of each set.
#:
#:     P  1037 tris  17 bones  20 mounts
#:     H  1382 tris  15 bones  14 mounts
#:     K   995 tris   1 bone    0 mounts
#:     A   272 tris   1 bone    1 mount
#:     G   342 tris  35 bones   4 mounts
#:     F     1 tri    1 bone    0 mounts
#:
#: Only four of those are the aircraft. `G`'s bones are all `LDGN`, `LG`, `FSUS`
#: and `LSUS`/`RSUS`, and its mount points are `GRND_F`/`GRND_L`/`GRND_R` -- it
#: is the **landing gear**, a separate model that happens to share the naming
#: scheme, and putting an airframe in it gives the aircraft a second fuselage
#: where its wheels should be. `F` is a single triangle and a `LUBR` bone: a
#: marker, not a model.
LOD_ROLES = {
    "P": "in flight -- the one you fly and see in the air",
    "H": "hangar and briefing; usually the most detailed, and carries the "
         "weapon-bay bones",
    "K": "a rigid copy, one bone and no mount points",
    "A": "low detail; the set the .DMO cutscene scripts name for actors",
    "G": "the landing gear, not a level of detail -- LDGN/LG/FSUS bones and "
         "the GRND ground-contact points",
    "F": "a single triangle and a LUBR bone; a marker rather than a model",
}

#: The levels of detail that are the aircraft itself, and so the ones a
#: replacement should go into. Leaving `G` and `F` alone is not caution, it is
#: correctness: they are different objects.
AIRFRAME_LODS = ("P", "H", "K", "A")
ENVMAP_RIDS = {506: "EFF_REF1.PDW", 507: "EFF_REF0.PDW"}


class Socket:
    """A `.PMD` locator -- a mount point, relative to the bone it rides on.

    `bone` is the locator's own first byte, which `sub_1B5940` feeds straight to
    `sub_1B5B8C` to pick a node world matrix; see `pmd.Locator`. So a socket is
    *not* in model space unless its bone happens to be the root, and drawing one
    means `socket.matrix @ world[socket.bone]`.
    """

    __slots__ = ("name", "matrix", "bone")

    def __init__(self, name, matrix, bone=0):
        self.name = name
        self.matrix = matrix          # 4x4 row-major, game axes, bone-relative
        self.bone = bone              # the node it hangs off

    @property
    def kind(self) -> int:
        """The old name for `bone`, kept so older callers still read."""
        return self.bone

    def locator(self, index: int = 0) -> pmd_mod.Locator:
        """Back to the 48-byte record, ready for `build_pmd`."""
        return pmd_mod.Locator(index, self.bone, self.name,
                               tuple(float(x) for x in self.matrix[3, :3]),
                               pmd_mod.euler_xyz(self.matrix))

    def __repr__(self):
        return f"<Socket {self.name!r} bone={self.bone}>"


class SubMesh:
    """One draw batch, flattened into exchange-ready arrays."""

    __slots__ = ("material", "positions", "normals", "uvs", "joints",
                 "weights", "indices", "bones", "source")

    def __init__(self, material, positions, normals, uvs, joints, weights,
                 indices, bones, source):
        self.material = material
        self.positions = positions    # (V, 3) float32, game axes
        self.normals = normals        # (V, 3) float32 or None
        self.uvs = uvs                # (V, 2) float32 or None
        self.joints = joints          # (V, 4) uint16, bone indices
        self.weights = weights        # (V, 4) float32, rows sum to 1
        self.indices = indices        # (T, 3) int32
        self.bones = bones            # the batch's palette slots, in order
        self.source = source          # the Batch it came from

    def __repr__(self):
        return (f"<SubMesh {self.material.name()} {len(self.positions)}v "
                f"{len(self.indices)}t>")


class Clip:
    """An `.ANM` bound to a skeleton: per-bone channels, unmatched nodes dropped."""

    __slots__ = ("name", "source", "frame_count", "loops", "channels",
                 "unmatched", "skeleton_bones")

    def __init__(self, name, source, frame_count, loops, channels, unmatched,
                 skeleton_bones=()):
        self.name = name
        self.source = source
        self.frame_count = frame_count
        self.loops = loops
        self.channels = channels      # bone index -> anm.Node
        self.unmatched = unmatched    # node names with no bone
        self.skeleton_bones = skeleton_bones

    @property
    def fps(self) -> float:
        return anm_mod.FPS

    @property
    def duration(self) -> float:
        return self.frame_count / anm_mod.FPS

    def pose(self, frame: float) -> list[np.ndarray]:
        """Local matrices for every bone at `frame`, game axes, row-major."""
        from .convert import compose
        out = []
        for i, b in enumerate(self.skeleton_bones):
            node = self.channels.get(i)
            if node is None:
                out.append(b.local.copy())
            else:
                out.append(compose(node.translation.sample(frame),
                                   node.rotation.sample(frame),
                                   node.scale.sample(frame)))
        return out

    def __repr__(self):
        return (f"<Clip {self.name} {self.frame_count}f "
                f"{len(self.channels)} channels{' loop' if self.loops else ''}>")


class Model:
    """A `.PMD` with its texture resolved and its batches flattened."""

    def __init__(self, name: str, source: pmd_mod.Pmd):
        self.name = name
        self.source = source
        self.bones = source.bones
        self.meshes: list[SubMesh] = []
        self.sockets: list[Socket] = []
        self.texture: pdw_mod.Pdw | None = None
        self.texture_name = ""
        self.envmaps: dict[int, pdw_mod.Pdw] = {}
        self.clips: list[Clip] = []
        self.blend: mpd_mod.Mpd | None = None    # the .MPD control-surface table
        #: The bytes it was parsed from, so an exporter can carry the mixer
        #: with the model rather than leaving it behind.
        self.blend_raw: bytes | None = None

    @property
    def radius(self) -> float:
        return self.source.sphere_radius

    def world_bind(self):
        return self.source.world_bind()

    def bounds(self):
        if not self.meshes:
            return np.zeros(3), np.zeros(3)
        allp = np.concatenate([m.positions for m in self.meshes])
        return allp.min(0), allp.max(0)

    def weight_census(self) -> dict[int, int]:
        """Bone index -> how many vertices are actually weighted to it.

        The half of "will it move?" that is easy to overlook. A control surface
        deflects because a `.MPD` rule names a bone, the clip moves that bone,
        and **geometry is skinned to it**. Get the first two right and skip the
        third and the aircraft flies with a working, invisible elevator: every
        bone animating exactly as it should with nothing attached to any of them.
        That is the usual reason a replacement looks completely rigid.
        """
        out = {b.index: 0 for b in self.bones}
        for sm in self.meshes:
            j, w = sm.joints, sm.weights
            for c in range(j.shape[1]):
                live = w[:, c] > 0.01
                if not live.any():
                    continue
                idx, counts = np.unique(j[:, c][live], return_counts=True)
                for b, n in zip(idx, counts):
                    out[int(b)] = out.get(int(b), 0) + int(n)
        return out

    def triangle_count(self) -> int:
        return sum(len(m.indices) for m in self.meshes)

    def vertex_count(self) -> int:
        return sum(len(m.positions) for m in self.meshes)

    def __repr__(self):
        return (f"<Model {self.name} {len(self.bones)} bones "
                f"{len(self.meshes)} meshes {self.triangle_count()} tris "
                f"{len(self.clips)} clips>")


def _flatten(batch: pmd_mod.Batch) -> SubMesh | None:
    if not len(batch.indices):
        return None
    pos = batch.positions()
    nrm = batch.normals()
    uv = batch.uvs()
    w = batch.weights()
    nv = len(pos)

    joints = np.zeros((nv, 4), np.uint16)
    weights = np.zeros((nv, 4), np.float32)
    nslot = min(w.shape[1], 4)
    for s in range(nslot):
        # A batch binds up to eight palette slots but never more than four
        # weights; slot s of a vertex selects bones[s].
        joints[:, s] = batch.bones[s] if s < len(batch.bones) else batch.bones[0]
        weights[:, s] = w[:, s]
    if nslot == 0:
        joints[:, 0] = batch.bones[0]
        weights[:, 0] = 1.0

    return SubMesh(batch.material, pos, nrm, uv, joints, weights,
                   batch.indices, list(batch.bones), batch)


def sockets_from(src: pmd_mod.Pmd) -> list[Socket]:
    """The locator table as `Socket`s, with the two shipped out-of-range node
    indices (`FIG02G`'s `GLGT00`, `GRD17D0`'s `GRND`) clamped onto the root."""
    n = len(src.bones)
    return [Socket(loc.name, loc.matrix(), loc.node if loc.node < n else 0)
            for loc in src.locators]


def build_model(archive, pmd_name: str, texture_name: str | None = None,
                region: str | None = None) -> Model:
    """Parse a `.PMD` and attach its texture, sockets and env maps."""
    src = pmd_mod.parse(archive.get(pmd_name, region), pmd_name)
    m = Model(pmd_name, src)

    for b in src.batches:
        sm = _flatten(b)
        if sm is not None:
            m.meshes.append(sm)

    m.sockets += sockets_from(src)

    if texture_name:
        try:
            m.texture = pdw_mod.parse(archive.get(texture_name), texture_name)
            m.texture_name = texture_name
        except (KeyError, ValueError):
            m.texture = None

    for rid in sorted({sm.material.envmap_rid for sm in m.meshes
                       if sm.material.envmap_rid}):
        try:
            m.envmaps[rid] = pdw_mod.parse(archive.get_by_rid(rid),
                                           ENVMAP_RIDS.get(rid, str(rid)))
        except (KeyError, ValueError):
            pass
    return m


def bind_clip(model: Model, clip_src: anm_mod.Anm, name: str = "") -> Clip:
    """Match an `.ANM`'s nodes to the model's bones by name, case-insensitively.

    `sub_1F0C70` looks a bone up with `str_casecmp`, and matching is by name and
    never by index -- a cutscene clip routinely targets a model whose bone order
    differs.
    """
    by_name = {b.name.upper(): b.index for b in model.bones}
    channels, unmatched = {}, []
    for node in clip_src.nodes:
        idx = by_name.get(node.name.upper())
        if idx is None:
            unmatched.append(node.name)
        else:
            channels[idx] = node
    return Clip(name or clip_src.name, clip_src, clip_src.frame_count,
                clip_src.loops, channels, unmatched, model.bones)


# -- aircraft ---------------------------------------------------------------

class Aircraft:
    def __init__(self, index: int, lod: str, colour: int, model: Model,
                 short_name: str = "", long_name: str = ""):
        self.index = index
        self.lod = lod
        self.colour = colour
        self.model = model
        self.short_name = short_name
        self.long_name = long_name

    @property
    def label(self) -> str:
        n = self.long_name or self.short_name or f"FIG{self.index:02d}"
        return f"FIG{self.index:02d}  {n}"

    def __repr__(self):
        return f"<Aircraft FIG{self.index:02d}{self.lod} {self.label!r}>"


def available_lods(archive, index: int) -> list[str]:
    return [s for s in LOD_SUFFIXES
            if archive.find(f"FIG{index:02d}{s}.PMD")]


def available_colours(archive, index: int, lod: str) -> list[int]:
    out = []
    for c in range(8):
        if archive.find(f"FIG{index:02d}{lod}_{c}.PDW"):
            out.append(c)
    return out


def roster(archive, lang: str = "EN") -> list[tuple[int, str, str]]:
    """Every `FIG##` with a model on the disc, with its names."""
    names = prm.aircraft_names(archive, lang)
    out = []
    for i in range(64):
        if not available_lods(archive, i):
            continue
        short, long = names.get(i, ("", ""))
        out.append((i, short, long))
    return out


def load_aircraft(archive, index: int, lod: str | None = None, colour: int = 0,
                  with_clips: bool = True, lang: str = "EN") -> Aircraft:
    """The `sub_69F34` name set, resolved."""
    lods = available_lods(archive, index)
    if not lods:
        raise KeyError(f"no model for FIG{index:02d}")
    lod = (lod or lods[0]).upper()
    if lod not in lods:
        raise KeyError(f"FIG{index:02d} has no LOD {lod!r} (have {''.join(lods)})")

    stem = f"FIG{index:02d}{lod}"
    cols = available_colours(archive, index, lod)
    if colour not in cols and cols:
        colour = cols[0]
    tex = f"{stem}_{colour}.PDW" if cols else None

    model = build_model(archive, f"{stem}.PMD", tex)

    if with_clips:
        # `sub_69F34` loads `fig%02d<lod>00.ANM`, so the clip that belongs to
        # this LOD shares its letter. The others are for the sibling models --
        # `FIG02G00.ANM` drives the gear bones that only `FIG02G.PMD` has -- so
        # they bind with most of their nodes unmatched. Keep them, but put the
        # matching one first.
        for e in archive.glob("ANM", prefix=f"FIG{index:02d}"):
            try:
                src = anm_mod.parse(archive.read(e), e.name)
            except ValueError:
                continue
            clip = bind_clip(model, src, e.name)
            if clip.channels:
                model.clips.append(clip)
        own = f"FIG{index:02d}{lod}"
        model.clips.sort(key=lambda c: (not c.name.upper().startswith(own),
                                        len(c.unmatched), c.name))

    # `sub_4D71C` builds `FIG%02d.MPD` -- no LOD letter -- and hands it to
    # `Anim_BlendEval` with the control inputs. It drives the same bones the
    # clips do, so it belongs with the model rather than beside it.
    try:
        model.blend_raw = archive.get(f"FIG{index:02d}.MPD")
        model.blend = mpd_mod.parse(model.blend_raw, f"FIG{index:02d}.MPD")
    except (KeyError, ValueError):
        model.blend = model.blend_raw = None

    short, long = prm.aircraft_names(archive, lang).get(index, ("", ""))
    return Aircraft(index, lod, colour, model, short, long)
