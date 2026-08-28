"""Reading a glTF 2.0 file back in: geometry, skeleton, mount points, animation.

This is the other half of `export/gltf.py`, and it is deliberately asymmetric:
the exporter writes whatever the model has, the importer accepts only what can
be turned into a `.PMD` and says plainly when something cannot.

Everything it can find, it reads:

    mesh primitives          -> batches, winding flipped
    skin joints + the IBMs   -> a bone table and a matrix palette
    empties under a joint    -> the locator table (mount points)
    animations               -> `.ANM` clips at 60 fps
    baseColorTexture         -> the `.PDW` skin

What the caller *does* with the skeleton is a separate decision, made in
`replace.py`. Keeping the donor's is still the safe default and is what lets a
replacement inherit the aircraft's working control surfaces: `.ANM` clips bind
to bones by name and supply absolute local transforms, and `.MPD` blend rules
address animation nodes that resolve through the same names. Author a mesh
weighted to `ELVL` and `ELVR` and the elevators move in game with no further
work. Bring your own skeleton and those two files have to be rewritten with it,
which is exactly what `replace.py` arranges.

Vertex weights name their bones rather than numbering them -- `joint_names` is a
list of names and `JOINTS_0` indexes into it -- because an aircraft's levels of
detail do not share a skeleton, so an index resolved against one of them means
nothing to the rest.

Axes need no conversion. glTF is +X right, +Y up, -Z forward, and so is the
game -- see `convert.py`. Winding does need converting: glTF is
counter-clockwise and the game draws clockwise front faces. Matrices do too:
glTF is column-major with `v' = M*v`, the game row-major with `v' = v*M`.
"""

from __future__ import annotations

import base64
import json
import struct
from pathlib import Path

import numpy as np

from . import anm as anm_mod
from . import build_pdw
from . import names as names_mod
from . import convert
from . import pmd as pmd_mod

_COMPONENT = {5120: ("i1", 1), 5121: ("u1", 1), 5122: ("i2", 2),
              5123: ("u2", 2), 5125: ("u4", 4), 5126: ("f4", 4)}
_COUNT = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}

#: glTF alphaMode -> the render-state nibble (see pmd.BLEND_MODES)
_NIBBLE = {"OPAQUE": 2, "MASK": 0, "BLEND": 1}


class ImportError_(Exception):
    pass


class Gltf:
    def __init__(self, path):
        path = Path(path)
        self.path = path
        blob = path.read_bytes()
        if blob[:4] == b"glTF":
            _magic, ver, _total = struct.unpack_from("<III", blob, 0)
            if ver != 2:
                raise ImportError_(f"{path.name}: glTF version {ver}, expected 2")
            self.json, self.bin = None, b""
            off = 12
            while off + 8 <= len(blob):
                ln, kind = struct.unpack_from("<II", blob, off)
                body = blob[off + 8:off + 8 + ln]
                if kind == 0x4E4F534A:
                    self.json = json.loads(body.decode("utf-8"))
                elif kind == 0x004E4942:
                    self.bin = body
                off += 8 + ln
            if self.json is None:
                raise ImportError_(f"{path.name}: no JSON chunk")
        else:
            self.json = json.loads(blob.decode("utf-8"))
            self.bin = b""
        self._buffers = {}

    # -- accessors
    def buffer(self, i: int) -> bytes:
        if i in self._buffers:
            return self._buffers[i]
        b = self.json["buffers"][i]
        uri = b.get("uri")
        if uri is None:
            data = self.bin
        elif uri.startswith("data:"):
            data = base64.b64decode(uri.split(",", 1)[1])
        else:
            from urllib.parse import unquote
            data = (self.path.parent / unquote(uri)).read_bytes()
        self._buffers[i] = data
        return data

    def view_bytes(self, i: int) -> bytes:
        v = self.json["bufferViews"][i]
        d = self.buffer(v.get("buffer", 0))
        o = v.get("byteOffset", 0)
        return d[o:o + v["byteLength"]]

    def accessor(self, i: int) -> np.ndarray:
        a = self.json["accessors"][i]
        n, ncomp = a["count"], _COUNT[a["type"]]
        ty, size = _COMPONENT[a["componentType"]]
        if "bufferView" not in a:
            return np.zeros((n, ncomp), np.float64)
        v = self.json["bufferViews"][a["bufferView"]]
        raw = self.buffer(v.get("buffer", 0))
        base = v.get("byteOffset", 0) + a.get("byteOffset", 0)
        stride = v.get("byteStride") or size * ncomp
        if stride == size * ncomp:
            arr = np.frombuffer(raw, "<" + ty, n * ncomp, base)
            arr = arr.reshape(n, ncomp)
        else:                                        # interleaved
            arr = np.zeros((n, ncomp), "<" + ty)
            for k in range(n):
                arr[k] = np.frombuffer(raw, "<" + ty, ncomp, base + k * stride)
        arr = arr.astype(np.float64) if ty == "f4" else arr.astype(np.int64)
        if a.get("normalized") and ty in ("u1", "u2", "i1", "i2"):
            denom = {"u1": 255.0, "u2": 65535.0, "i1": 127.0, "i2": 32767.0}[ty]
            arr = arr.astype(np.float64) / denom
        return arr

    # -- node transforms
    def node_matrix(self, i: int) -> np.ndarray:
        n = self.json["nodes"][i]
        if "matrix" in n:
            return np.array(n["matrix"], np.float64).reshape(4, 4).T
        m = np.eye(4)
        q = n.get("rotation", [0, 0, 0, 1])
        s = n.get("scale", [1, 1, 1])
        t = n.get("translation", [0, 0, 0])
        r = convert.quat_to_matrix(q).T
        m[:3, :3] = r[:3, :3] * np.array(s)
        m[:3, 3] = t
        return m

    def parents(self) -> dict[int, int]:
        out = {}
        for i, n in enumerate(self.json.get("nodes", [])):
            for c in n.get("children", ()):
                out[c] = i
        return out

    def world_matrices(self) -> list[np.ndarray]:
        nodes = self.json.get("nodes", [])
        parent = {}
        for i, n in enumerate(nodes):
            for c in n.get("children", ()):
                parent[c] = i
        out = []
        for i in range(len(nodes)):
            m = self.node_matrix(i)
            j = i
            while j in parent:
                j = parent[j]
                m = self.node_matrix(j) @ m
            out.append(m)
        return out

    # -- images
    def image_rgba(self, i: int):
        img = self.json["images"][i]
        if "bufferView" in img:
            data = self.view_bytes(img["bufferView"])
        elif img.get("uri", "").startswith("data:"):
            data = base64.b64decode(img["uri"].split(",", 1)[1])
        elif "uri" in img:
            from urllib.parse import unquote
            data = (self.path.parent / unquote(img["uri"])).read_bytes()
        else:
            raise ImportError_("image has neither a bufferView nor a uri")
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            raise ImportError_(
                "textures must be PNG. glTF allows JPEG and this importer has "
                "no JPEG decoder; re-export the texture as PNG.")
        import tempfile
        import os
        fd, tmp = tempfile.mkstemp(suffix=".png")
        try:
            os.write(fd, data)
            os.close(fd)
            return build_pdw.from_png(tmp)
        finally:
            os.unlink(tmp)


def clean_name(s: str, limit: int = 11) -> str:
    """A glTF node name as an 11-character `.PMD` / `.ANM` name.

    Blender's `.001` duplicate suffix goes, because it is an artefact of the
    scene rather than part of the name, and what is left is truncated to the
    eleven bytes the bone and locator records hold.
    """
    s = (s or "").strip()
    head, dot, tail = s.rpartition(".")
    if dot and len(tail) == 3 and tail.isdigit() and head:
        s = head
    return s.encode("latin-1", "replace").decode("latin-1")[:limit]


def _unique(name: str, taken: set[str], limit: int = 11) -> str:
    if name.upper() not in taken and name:
        taken.add(name.upper())
        return name
    stem = (name or "N")[:limit - 2]
    for i in range(1, 1000):
        cand = f"{stem}{i}"[:limit]
        if cand.upper() not in taken:
            taken.add(cand.upper())
            return cand
    raise ImportError_(f"cannot find a free name near {name!r}")


def _row(m_col: np.ndarray) -> np.ndarray:
    """A column-major glTF matrix as the game's row-major one."""
    return np.asarray(m_col, np.float64).T


class Skeleton:
    """A bone table read out of a glTF skin, plus the map back to glTF nodes."""

    __slots__ = ("bones", "world", "node_of_bone", "bone_of_node", "prefix")

    def __init__(self, bones, world, node_of_bone, bone_of_node, prefix):
        self.bones = bones                  # list[pmd.Bone]
        self.world = world                  # bind world per bone, row-major
        self.node_of_bone = node_of_bone    # bone index -> glTF node
        self.bone_of_node = bone_of_node    # glTF node -> bone index
        # Static transform between a joint and its parent joint, folded into
        # animation so an armature object node or a stray empty in the chain
        # does not displace the result.
        self.prefix = prefix

    @property
    def names(self) -> list[str]:
        return [b.name for b in self.bones]

    def __repr__(self):
        return f"<Skeleton {len(self.bones)} bones>"


def read_skeleton(g: Gltf, scale: float = 1.0) -> Skeleton | None:
    """The skin's joints as a `.PMD` bone table, parents before children.

    The bind pose comes from `inverseBindMatrices` rather than from the joint
    nodes' own transforms, because that is the pose the vertices were skinned
    against; the node transforms are only whatever the file happened to be saved
    in. A glTF inverse bind is column-major, and the game's is the same matrix
    row-major, so the flat sixteen floats transfer across unchanged -- reshaping
    them 4x4 *is* the transpose.
    """
    js = g.json
    skins = js.get("skins", [])
    if not skins:
        return None
    nodes = js.get("nodes", [])
    parents = g.parents()
    world_col = g.world_matrices()

    bind: dict[int, np.ndarray] = {}          # glTF node -> bind world, row-major
    order: list[int] = []
    for skin in skins:
        joints = skin.get("joints", [])
        ibm = None
        if "inverseBindMatrices" in skin:
            ibm = g.accessor(skin["inverseBindMatrices"]).reshape(-1, 4, 4)
        for k, node in enumerate(joints):
            if node in bind:
                continue
            if ibm is not None and k < len(ibm):
                try:
                    w = np.linalg.inv(np.asarray(ibm[k], np.float64))
                except np.linalg.LinAlgError:
                    w = _row(world_col[node])
            else:
                w = _row(world_col[node])
            if scale != 1.0:
                w = w.copy()
                w[3, :3] *= scale
            bind[node] = w
            order.append(node)
    if not order:
        return None

    # A joint's parent is its nearest ancestor that is also a joint.
    def parent_joint(n):
        p = parents.get(n)
        while p is not None and p not in bind:
            p = parents.get(p)
        return p

    # Depth first from the roots, so parents always precede their children.
    kids: dict[int | None, list[int]] = {}
    for n in order:
        kids.setdefault(parent_joint(n), []).append(n)
    sorted_nodes: list[int] = []

    def walk(p):
        for n in kids.get(p, ()):
            sorted_nodes.append(n)
            walk(n)
    walk(None)
    for n in order:                            # any cycle survivor, defensively
        if n not in sorted_nodes:
            sorted_nodes.append(n)

    bone_of_node = {n: i for i, n in enumerate(sorted_nodes)}
    taken: set[str] = set()
    specs, prefix = [], {}
    for i, n in enumerate(sorted_nodes):
        nm = _unique(clean_name(nodes[n].get("name") or f"BONE{i}"), taken)
        p = parent_joint(n)
        pi = bone_of_node.get(p, -1) if p is not None else -1
        local = bind[n] if pi < 0 else bind[n] @ np.linalg.inv(bind[sorted_nodes[pi]])
        specs.append((nm, pi, local))
        # Everything between this joint and its parent joint, accumulated.
        pre = np.eye(4)
        a = parents.get(n)
        while a is not None and a != p:
            pre = pre @ _row(g.node_matrix(a))
            a = parents.get(a)
        if scale != 1.0:
            pre = pre.copy()
            pre[3, :3] *= scale
        prefix[i] = pre

    from . import build_pmd
    bones = build_pmd.make_bones(specs)
    world = [bind[n] for n in sorted_nodes]
    return Skeleton(bones, world, sorted_nodes, bone_of_node, prefix)


def read_locators(g: Gltf, skel: Skeleton | None,
                  scale: float = 1.0) -> list[pmd_mod.Locator]:
    """Mount points: nodes marked as locators, or empties parented to a joint.

    `export/gltf.py` writes each one as a child node of its bone carrying
    `extras.acx_locator`, and the Blender add-on writes the same custom property
    on an empty, so a round trip is exact. A model rigged elsewhere gets the
    fallback: a node with no mesh, no camera and no children, hanging off a
    joint, is a mount point -- which is what an empty is.
    """
    js = g.json
    nodes = js.get("nodes", [])
    parents = g.parents()
    world_col = g.world_matrices()
    joints = set()
    for skin in js.get("skins", []):
        joints.update(skin.get("joints", []))

    def nearest_joint(n):
        p = parents.get(n)
        while p is not None and p not in joints:
            p = parents.get(p)
        return p

    out: list[pmd_mod.Locator] = []
    taken: set[str] = set()
    for i, n in enumerate(nodes):
        extras = n.get("extras") or {}
        marked = bool(extras.get("acx_locator")) or "acx_node" in extras \
            or "acx_kind" in extras
        if not marked:
            if ("mesh" in n or "camera" in n or "skin" in n or n.get("children")
                    or i in joints):
                continue
            if nearest_joint(i) is None:
                continue

        bone, bone_world = 0, np.eye(4)
        if skel is not None:
            want = extras.get("acx_bone")
            b = None
            if want:
                b = next((k for k, x in enumerate(skel.bones)
                          if x.name.upper() == str(want).upper()), None)
            if b is None:
                j = nearest_joint(i)
                b = skel.bone_of_node.get(j) if j is not None else None
            if b is None and "acx_node" in extras:
                b = int(extras["acx_node"])
            if b is None or not 0 <= b < len(skel.bones):
                b = 0
            bone, bone_world = b, skel.world[b]

        w = _row(world_col[i])
        if scale != 1.0:
            w = w.copy()
            w[3, :3] *= scale
        m = w @ np.linalg.inv(bone_world)
        # A locator is a rotation and a translation; any scale on the empty is
        # display size, not data.
        basis = m[:3, :3]
        ln = np.linalg.norm(basis, axis=1, keepdims=True)
        m = m.copy()
        m[:3, :3] = basis / np.where(ln < 1e-12, 1.0, ln)
        name = _unique(clean_name(n.get("name") or f"LOC{len(out):02d}"), taken)
        out.append(pmd_mod.Locator(len(out), bone, name,
                                   tuple(float(x) for x in m[3, :3]),
                                   pmd_mod.euler_xyz(m)))
    return out


class ImportedClip:
    __slots__ = ("name", "frame_count", "loop", "nodes", "round_trip")

    def __init__(self, name, frame_count, loop, nodes, round_trip=False):
        self.name = name
        self.frame_count = frame_count
        self.loop = loop
        self.nodes = nodes            # list of build_anm.NodeTracks
        # True when this animation came out of `export/gltf.py` rather than
        # being authored: it carries the `acx_frames` extra the exporter writes.
        # Worth knowing, because a round trip should not be allowed to *reduce*
        # a clip and an authored animation is the whole point of importing one.
        self.round_trip = round_trip

    @property
    def moving(self) -> int:
        """Nodes with more than one key -- how much of this is real animation."""
        n = 0
        for node in self.nodes:
            for ch in (node.rotation, node.translation, node.scale):
                if ch is None:
                    continue
                frames = ch.frames if hasattr(ch, "frames") else ch[0]
                if len(frames) > 1:
                    n += 1
                    break
        return n

    def __repr__(self):
        return (f"<ImportedClip {self.name!r} {self.frame_count}f "
                f"{len(self.nodes)} nodes, {self.moving} moving>")


def _sampler(g: Gltf, anim, index, ncomp):
    """(frames at 60 Hz, values) for one animation sampler."""
    s = anim["samplers"][index]
    t = g.accessor(s["input"]).reshape(-1).astype(np.float64)
    v = g.accessor(s["output"]).astype(np.float64)
    if s.get("interpolation") == "CUBICSPLINE":
        # in-tangent, value, out-tangent per key; the game has no cubic channel.
        v = v.reshape(len(t), 3, -1)[:, 1, :]
    v = v.reshape(len(t), -1)
    if v.shape[1] != ncomp:
        raise ImportError_(f"sampler {index} has {v.shape[1]} components, "
                           f"expected {ncomp}")
    f = np.rint(t * anm_mod.FPS).astype(np.int32)
    f = np.maximum(f, 0)
    keep = np.concatenate(([True], np.diff(f) > 0)) if len(f) > 1 else np.array([True])
    return f[keep], v[keep]


def donor_skeleton(g: Gltf, donor: pmd_mod.Pmd) -> Skeleton | None:
    """A Skeleton over the donor's bones, for a glTF that has no skin.

    Animation channels target nodes, and a node is matched to a donor bone by
    name -- the same match build_pmd makes for joints -- so a file that animates
    `WING_L` drives the donor's `WING_L` whether or not it shipped a skin.
    Returns None when no animated node names a bone, since forcing the donor's
    rest pose through as a clip would only overwrite a good animation with a
    static one.
    """
    js = g.json
    by_name = {b.name.upper(): b.index for b in donor.bones}
    animated = set()
    for anim in js.get("animations", []):
        for ch in anim.get("channels", []):
            node = (ch.get("target") or {}).get("node")
            if node is not None:
                animated.add(node)
    bone_of_node, node_of_bone = {}, {}
    for node in animated:
        nm = (js.get("nodes", [])[node].get("name") or "").upper()
        b = by_name.get(nm)
        if b is not None:
            bone_of_node[node] = b
            node_of_bone[b] = node
    if not bone_of_node:
        return None
    return Skeleton(list(donor.bones), donor.world_bind(),
                    node_of_bone, bone_of_node, {})


def read_clips(g: Gltf, skel: Skeleton, scale: float = 1.0) -> list[ImportedClip]:
    """glTF animations as `.ANM` node track sets, one node per bone.

    Every bone gets a node whether it is animated or not, and an unanimated one
    holds its bind pose -- an `.ANM` track carries the node's absolute
    parent-relative transform rather than a delta, so "not animated" has to be
    written out as "this transform, forever". Keeping the node table equal to
    the bone table is also what lets `.MPD` slots and locator node bytes keep
    meaning the same thing; see `build_anm.build`.
    """
    from . import build_anm
    js = g.json
    out: list[ImportedClip] = []
    for ai, anim in enumerate(js.get("animations", [])):
        chans: dict[int, dict[str, tuple]] = {}
        for ch in anim.get("channels", []):
            tgt = ch.get("target") or {}
            node, path = tgt.get("node"), tgt.get("path")
            b = skel.bone_of_node.get(node)
            if b is None or path not in ("translation", "rotation", "scale"):
                continue
            ncomp = 4 if path == "rotation" else 3
            try:
                chans.setdefault(b, {})[path] = _sampler(g, anim, ch["sampler"],
                                                         ncomp)
            except (KeyError, IndexError, ImportError_):
                continue
        if not chans:
            continue

        last = 0
        for row in chans.values():
            for f, _v in row.values():
                if len(f):
                    last = max(last, int(f[-1]))

        nodes = []
        for i, bone in enumerate(skel.bones):
            row = chans.get(i, {})
            pre = skel.prefix.get(i)
            static = pre is None or np.abs(pre - np.eye(4)).max() < 1e-9
            if not row:
                r, t, s = build_anm.from_matrix(bone.local)
            elif static:
                r = row.get("rotation")
                t = row.get("translation")
                s = row.get("scale")
                if t is not None and scale != 1.0:
                    t = (t[0], t[1] * scale)
                bt, bq, bs = convert.decompose(bone.local)
                r = r if r is not None else build_anm.constant(bq, True)
                t = t if t is not None else build_anm.constant(bt)
                s = s if s is not None else build_anm.constant(bs)
            else:
                # The joint hangs off something static -- an armature object
                # node, usually. Fold that in, which needs the three channels
                # resampled onto one frame list and recomposed.
                frames = sorted({int(f) for ch in row.values() for f in ch[0]})
                mats = []
                bt, bq, bs = convert.decompose(bone.local)
                for fr in frames:
                    q = _sample(row.get("rotation"), fr, bq, True)
                    tr = _sample(row.get("translation"), fr, bt) * scale
                    sc = _sample(row.get("scale"), fr, bs)
                    mats.append(convert.compose(tr, q, sc) @ pre)
                r, t, s = build_anm.tracks_from_matrices(frames, mats)
            nodes.append(build_anm.NodeTracks(bone.name, bone.parent, r, t, s))

        extras = anim.get("extras") or {}
        out.append(ImportedClip(
            clean_name(anim.get("name") or f"ANIM{ai}", 32),
            int(extras.get("acx_frames") or (last + 1)),
            bool(extras.get("acx_loop", False)), nodes,
            "acx_frames" in extras))
    return out


def _sample(channel, frame, default, rotation=False):
    """Value of a (frames, values) channel at `frame`, the engine's way."""
    if channel is None:
        return np.asarray(default, np.float64)
    f, v = channel
    if not len(f):
        return np.asarray(default, np.float64)
    i = int(np.searchsorted(f, frame, side="right")) - 1
    if i < 0:
        return v[0]
    if i >= len(f) - 1:
        return v[-1]
    u = 0.0 if f[i + 1] == f[i] else (frame - f[i]) / (f[i + 1] - f[i])
    a, b = v[i], v[i + 1]
    if rotation:
        w = -(1.0 - u) if float(np.dot(a, b)) < 0.0 else (1.0 - u)
        q = w * a + u * b
        n = np.linalg.norm(q)
        return q / n if n > 1e-8 else q
    return (1.0 - u) * a + u * b


def load(path, donor: pmd_mod.Pmd, scale: float = 1.0, fit: bool = False,
         default_flags: int | None = None):
    """glTF -> (meshes for `build_pmd.build`, texture as (rgba, w, h) or None).

    `donor` is the model being replaced; its bone names are what incoming
    joints are matched against.
    """
    g = Gltf(path)
    js = g.json

    # Bind by meaning before anything reads a name. Exporters decorate --
    # `Armature|ELVL`, `mixamorig:ELVL`, `Bone_ELVL`, `ELVL.001` -- and every
    # stage downstream binds by name: the skeleton, the locators' parents, the
    # clips' node table and the `.MPD` slots that address it. Renaming the
    # nodes once here is what stops a rig that is only spelled differently from
    # arriving with its control surfaces dead.
    node_renames = _align_nodes(g, donor)

    world = g.world_matrices()
    bone_of = {b.name.upper(): b.index for b in donor.bones}

    # Joints are resolved to NAMES, not to donor bone indices, and the mapping
    # to indices happens in build_pmd against whichever skeleton is being
    # written. An aircraft's LODs do not share a skeleton -- FIG02P has 13
    # bones and FIG02K has one -- so an index resolved against the first one is
    # meaningless for the rest.
    joint_names: list[str] = []
    name_slot: dict[str, int] = {}
    joint_map: dict[int, list[int]] = {}
    for si, skin in enumerate(js.get("skins", [])):
        m = []
        for node in skin["joints"]:
            nm = js["nodes"][node].get("name") or ""
            if nm not in name_slot:
                name_slot[nm] = len(joint_names)
                joint_names.append(nm)
            m.append(name_slot[nm])
        joint_map[si] = m
    unmatched = sorted({n for n in joint_names if n.upper() not in bone_of})

    meshes = []
    for ni, node in enumerate(js.get("nodes", [])):
        if "mesh" not in node:
            continue
        mesh = js["meshes"][node["mesh"]]
        skin = node.get("skin")
        jm = joint_map.get(skin) if skin is not None else None
        # A skinned mesh's own node transform is ignored by glTF; an unskinned
        # one is placed by it.
        xf = None if skin is not None else world[ni]

        for prim in mesh.get("primitives", []):
            if prim.get("mode", 4) != 4:
                continue                       # only TRIANGLES
            at = prim["attributes"]
            if "POSITION" not in at:
                continue
            pos = g.accessor(at["POSITION"]).astype(np.float64)
            nv = len(pos)
            if "indices" in prim:
                idx = g.accessor(prim["indices"]).reshape(-1).astype(np.int32)
            else:
                idx = np.arange(nv, np.int32)
            tris = idx.reshape(-1, 3)

            nrm = (g.accessor(at["NORMAL"]).astype(np.float64)
                   if "NORMAL" in at else None)
            uvs = (g.accessor(at["TEXCOORD_0"]).astype(np.float64)
                   if "TEXCOORD_0" in at else np.zeros((nv, 2)))

            if xf is not None:
                pos = pos @ xf[:3, :3].T + xf[:3, 3]
                if nrm is not None:
                    nrm = nrm @ np.linalg.inv(xf[:3, :3])

            joints = np.zeros((nv, 4), np.int32)   # slots into `joint_names`
            weights = np.zeros((nv, 4), np.float64)
            if jm is not None and "JOINTS_0" in at and "WEIGHTS_0" in at:
                j = g.accessor(at["JOINTS_0"]).astype(np.int32)
                w = g.accessor(at["WEIGHTS_0"]).astype(np.float64)
                for c in range(min(4, j.shape[1])):
                    joints[:, c] = [jm[x] if 0 <= x < len(jm) else 0
                                    for x in j[:, c]]
                    weights[:, c] = w[:, c]
                tot = weights.sum(1, keepdims=True)
                np.divide(weights, tot, out=weights, where=tot > 1e-9)
                weights[tot[:, 0] <= 1e-9, 0] = 1.0
            else:
                weights[:, 0] = 1.0

            mat_flags, sub = _material(js, prim.get("material"), default_flags)
            meshes.append({
                "material": pmd_mod.Material(mat_flags, sub),
                "positions": pos, "normals": nrm,
                "uvs": uvs, "joints": joints, "weights": weights,
                # glTF is CCW, the game draws CW front faces.
                "indices": convert.flip_winding(tris),
            })

    if not meshes:
        raise ImportError_(f"{Path(path).name}: no triangle geometry found")

    # -- scale
    allp = np.concatenate([m["positions"] for m in meshes])
    if fit:
        centre = (allp.min(0) + allp.max(0)) / 2.0
        radius = float(np.linalg.norm(allp - centre, axis=1).max())
        if radius > 1e-6:
            scale = donor.sphere_radius / radius
    if scale != 1.0:
        for m in meshes:
            m["positions"] = m["positions"] * scale

    for m in meshes:
        if m["normals"] is None:
            m["normals"] = _face_normals(m["positions"], m["indices"])
        else:
            n = m["normals"]
            ln = np.linalg.norm(n, axis=1, keepdims=True)
            np.divide(n, ln, out=n, where=ln > 1e-9)

    tex = _first_texture(g, js)

    # Everything that carries a position has to move by the same factor, so the
    # skeleton, the mount points and the animation are read at the settled scale
    # rather than at the one the caller guessed.
    skel = read_skeleton(g, scale)
    locators = read_locators(g, skel, scale)

    # A file with no skin still has a bone table available -- the donor's -- so
    # its animations are read against that rather than dropped.
    anim_skel = skel
    borrowed = False
    if anim_skel is None and js.get("animations"):
        anim_skel = donor_skeleton(g, donor)
        borrowed = anim_skel is not None
    clips = read_clips(g, anim_skel, scale) if anim_skel is not None else []

    dropped = len(js.get("animations", [])) - len(clips)

    return meshes, tex, {
        "scale": scale,
        "unmatched_bones": unmatched,
        "joint_names": joint_names,
        "skeleton": skel,
        "bones": skel.bones if skel is not None else None,
        "locators": locators,
        "clips": clips,
        # So a caller can say why an animation did not arrive, rather than
        # leaving it looking like the file was not read.
        "clips_on_donor_skeleton": borrowed,
        "animations_dropped": max(dropped, 0),
        # Which incoming names were read as which of the donor's.
        "node_renames": node_renames,
        # The mixer this model was authored with, if it brought one.
        "mpd": _embedded_mpd(js),
        "mpd_nodes": (js.get("extras") or {}).get("acx_mpd_nodes") or [],
    }


def _embedded_mpd(js) -> bytes | None:
    """The `.MPD` an export of this toolkit put in `extras`, if present."""
    blob = (js.get("extras") or {}).get("acx_mpd")
    if not blob:
        return None
    try:
        data = base64.b64decode(blob)
    except Exception:                                          # noqa: BLE001
        return None
    return data if data[:4] == b".MPD" else None


def _align_nodes(g: Gltf, donor: pmd_mod.Pmd) -> dict:
    """Rewrite glTF node names to the donor's spelling where they clearly mean
    the same bone or locator.  Returns what changed."""
    want = [b.name for b in donor.bones] + [l.name for l in donor.locators]
    nodes = g.json.get("nodes", [])
    have = [n.get("name") for n in nodes if n.get("name")]
    if not have or not want:
        return {}
    mapping = names_mod.align(have, want)
    changed = {}
    for n in nodes:
        nm = n.get("name")
        if not nm:
            continue
        hit = mapping.get(nm)
        if hit is not None and hit != nm:
            changed[nm] = hit
            n["name"] = hit
    return changed


def _material(js, index, default_flags):
    if index is None:
        return (2 if default_flags is None else default_flags), 0
    mat = js.get("materials", [])[index]
    extras = mat.get("extras") or {}
    if "acx_flags" in extras:          # came out of this toolkit; keep it exact
        return int(extras["acx_flags"]), int(extras.get("acx_subimage", 0))
    nibble = _NIBBLE.get(mat.get("alphaMode", "OPAQUE"), 2)
    flags = nibble
    if (mat.get("extensions") or {}).get("KHR_materials_unlit") is not None:
        flags |= 0x0100
    return (flags if default_flags is None else default_flags), 0


def _face_normals(pos, tris):
    n = np.zeros_like(pos)
    e1 = pos[tris[:, 1]] - pos[tris[:, 0]]
    e2 = pos[tris[:, 2]] - pos[tris[:, 0]]
    fn = np.cross(e1, e2)
    for c in range(3):
        np.add.at(n, tris[:, c], fn)
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    np.divide(n, ln, out=n, where=ln > 1e-9)
    # The game's winding is clockwise, so the outward normal is the negated
    # right-handed face normal -- the same 0-of-7,384 result convert.py records.
    return -n


def _first_texture(g, js):
    for mat in js.get("materials", []):
        pbr = mat.get("pbrMetallicRoughness") or {}
        t = pbr.get("baseColorTexture")
        if t is None:
            continue
        tex = js["textures"][t["index"]]
        if "source" in tex:
            return g.image_rgba(tex["source"])
    if js.get("images"):
        return g.image_rgba(0)
    return None
