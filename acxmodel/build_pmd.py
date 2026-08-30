"""Writing a `.PMD` back out.

The reader in `pmd.py` says where every field is; this puts one together. What
it emits is deliberately the shape the disc is full of rather than the shape
that is smallest:

  * **non-indexed triangle lists**, one group of `(n=3, k)` per batch. That is
    `sub_1E7728`'s `n == 3` arm — one `PRIM(GU_TRIANGLES, 3k)` with the vertex
    pointer advancing `3k * stride` afterwards — and it is what 5,979 of the
    6,077 shipped batches use. The indexed arm exists and is decoded, but its
    inline per-group index arrays are the fiddliest part of the format and
    getting them wrong is an infinite loading screen, not an error message.
  * **vertex type 0x?3A3**, differing only in weight count, which is the family
    5,955 shipped batches already use. Stride is 28 for all four.

By default the skeleton is **not** authored here: a replacement keeps the bone
table and matrix palette of the model it replaces, because

  * `.ANM` clips bind to bones by name (`sub_1F0C70`, case-insensitive) and
    supply absolute local transforms, so the bind pose has to be the one the
    clip was authored against or every animated part snaps;
  * `.MPD` blend rules address animation node indices, which resolve through
    those same names.

That is what lets a replacement inherit the aircraft's working control surfaces
for free, and it is still the default. Pass `bones=` to author one instead --
`replace.py` does, and then it rewrites the `.ANM` clips and the `.MPD` node ids
to match, which is what keeps the two bullets above true of a skeleton the
aircraft has never seen.

Forty bones is the ceiling. That is the largest the disc ships (`FIG34G.PMD`),
and the engine's clip binder (`sub_1B06D4`) gathers node pointers into a
`void *[128]` on the stack, so there is headroom but not a documented limit.
"""

from __future__ import annotations

import struct

import numpy as np

from . import pmd as pmd_mod

VTYPE_FOR_WEIGHTS = {1: 0x0003A3, 2: 0x0043A3, 3: 0x0083A3, 4: 0x00C3A3,
                     5: 0x0103A3, 6: 0x0143A3, 7: 0x0183A3, 8: 0x01C3A3}
STRIDE = 28
MAX_BONES = 40                      # FIG34G.PMD, the largest on the disc
MAX_BONES_PER_BATCH = 4
MAX_BONES_PER_BATCH_CEILING = max(VTYPE_FOR_WEIGHTS)
MAX_TRIS_PER_GROUP = 21845          # PRIM's count field is 16 bits: 3k <= 65535


class BuildError(Exception):
    pass


def make_bones(specs) -> list[pmd_mod.Bone]:
    """(name, parent, local) triples -> `pmd.Bone`s with their inverse binds.

    The palette's second 64 bytes are the inverse of the bind *world* matrix, and
    the world matrix is the local chain accumulated parent-first -- inverting the
    accumulation reproduces the stored value for 3,516 of 3,516 shipped bones to
    within 7.3e-5, which is where that reading comes from. So authoring one is a
    matter of accumulating and inverting, and the parents must come first.
    """
    bones: list[pmd_mod.Bone] = []
    world: list[np.ndarray] = []
    for i, (name, parent, local) in enumerate(specs):
        parent = -1 if parent is None else int(parent)
        if parent >= i:
            raise BuildError(f"bone {i} {name!r} has parent {parent}: a parent "
                             f"must come before its child in the table")
        m = np.asarray(local, np.float64).reshape(4, 4)
        w = m if parent < 0 else m @ world[parent]
        world.append(w)
        try:
            inv = np.linalg.inv(w)
        except np.linalg.LinAlgError:
            raise BuildError(f"bone {i} {name!r} has a singular bind matrix")
        bones.append(pmd_mod.Bone(i, parent, name, m, inv))
    return bones


def _partition(tri_bones, max_bones=MAX_BONES_PER_BATCH):
    """Group triangles into batches whose combined bone set fits the palette.

    Greedy and order-preserving: walk the triangles, keep adding to the current
    batch while its bone set stays within `max_bones`. Stock models are mostly
    one bone per batch, so on a model that came out of this toolkit in the
    first place this produces almost exactly the original batching.
    """
    batches, cur, curset = [], [], set()
    for i, bones in enumerate(tri_bones):
        if len(bones) > max_bones:
            raise BuildError(
                f"triangle {i} is weighted to {len(bones)} bones and a batch "
                f"palette holds {max_bones}")
        merged = curset | bones
        if cur and (len(merged) > max_bones or len(cur) >= MAX_TRIS_PER_GROUP):
            batches.append((cur, sorted(curset)))
            cur, curset = [i], set(bones)
        else:
            cur.append(i)
            curset = merged
    if cur:
        batches.append((cur, sorted(curset)))
    return batches


def _fit_triangle_palettes(tris, joints, wts, max_bones=MAX_BONES_PER_BATCH):
    wts = np.array(wts, np.float32)
    ninf = wts.shape[1]
    dropped = 0
    for t in tris:
        while True:
            used, live = {}, {}
            for v in t:
                n = 0
                for k in range(ninf):
                    if wts[v, k] > 0.0:
                        b = int(joints[v, k])
                        used[b] = used.get(b, 0.0) + float(wts[v, k])
                        n += 1
                live[int(v)] = n
            if len(used) <= max_bones:
                break
            removable = {}
            for v in t:
                if live[int(v)] <= 1:
                    continue
                for k in range(ninf):
                    if wts[v, k] > 0.0:
                        b = int(joints[v, k])
                        removable[b] = removable.get(b, 0.0) + float(wts[v, k])
            if not removable:
                break
            weakest = min(removable, key=lambda b: (removable[b], b))
            for v in t:
                for k in range(ninf):
                    if live[int(v)] <= 1:
                        break
                    if wts[v, k] > 0.0 and int(joints[v, k]) == weakest:
                        wts[v, k] = 0.0
                        live[int(v)] -= 1
                        dropped += 1
    tot = wts.sum(1, keepdims=True)
    np.divide(wts, tot, out=wts, where=tot > 1e-6)
    wts[tot[:, 0] <= 1e-6, 0] = 1.0
    return wts, dropped


def meshes_from(model) -> list[dict]:
    """A `scene.Model`'s flattened batches as `build`'s mesh dicts.

    The joint columns hold indices into *that model's* bone table, so pass its
    bone names as `joint_names` and a rename or a reorder carries the weights
    with it.
    """
    return [dict(material=sm.material, positions=sm.positions,
                 normals=sm.normals, uvs=sm.uvs, joints=sm.joints,
                 weights=sm.weights, indices=sm.indices)
            for sm in model.meshes]


def _vertex_format(nweight):
    return pmd_mod.VertexFormat(VTYPE_FOR_WEIGHTS[nweight])


def _encode_vertices(positions, normals, uvs, weights, nweight):
    """The 0x?3A3 vertex: u8 weights, f32 uv, s8 normal, f32 position."""
    fmt = _vertex_format(nweight)
    at = {f[0]: f[1] for f in fmt.fields}
    n = len(positions)
    buf = np.zeros((n, fmt.stride), np.uint8)

    w = np.clip(np.rint(weights[:, :nweight] * 128.0), 0, 255).astype(np.uint8)
    buf[:, at["weight"]:at["weight"] + nweight] = w

    uv = np.ascontiguousarray(uvs.astype("<f4"))
    buf[:, at["uv"]:at["uv"] + 8] = uv.view(np.uint8).reshape(n, 8)

    nrm = np.clip(np.rint(normals * 127.0), -128, 127).astype(np.int8)
    buf[:, at["normal"]:at["normal"] + 3] = nrm.view(np.uint8).reshape(n, 3)

    pos = np.ascontiguousarray(positions.astype("<f4"))
    buf[:, at["position"]:at["position"] + 12] = pos.view(np.uint8).reshape(n, 12)
    return buf.tobytes()


def build(donor: pmd_mod.Pmd, meshes, locators=None, bones=None,
          sphere=None, flags=None, joint_names=None, warnings=None,
          max_bones_per_batch=MAX_BONES_PER_BATCH) -> bytes:
    """Assemble a `.PMD`.

    `donor` supplies the skeleton (bone table + matrix palette) and, unless
    overridden, the locator table and flag word. `bones` replaces the skeleton
    -- a list of `pmd.Bone` (see `make_bones`) -- and `locators` the mount
    points. `meshes` is a list of dicts:

        {"material": pmd.Material,
         "positions": (V,3) float, "normals": (V,3) float,
         "uvs": (V,2) float, "joints": (V,4) int, "weights": (V,4) float,
         "indices": (T,3) int}

    all in game axes, with the game's clockwise winding already applied.

    `joint_names` makes `joints` hold slots into a list of bone *names* rather
    than donor bone indices, and each is resolved against this donor by name.
    That is what lets one imported mesh be written against every LOD of an
    aircraft, whose skeletons differ -- FIG02P has thirteen bones and FIG02K
    has one. A name with no bone here falls back to bone 0.
    """
    skeleton = list(donor.bones if bones is None else bones)
    remap = None
    if joint_names is not None:
        bone_of = {b.name.upper(): b.index for b in skeleton}
        remap = np.array([bone_of.get((n or "").upper(), 0)
                          for n in joint_names], np.int32)
    nbones = len(skeleton)
    if not 1 <= nbones <= MAX_BONES:
        raise BuildError(f"bone count {nbones} is outside 1..{MAX_BONES}")
    if not 1 <= max_bones_per_batch <= MAX_BONES_PER_BATCH_CEILING:
        raise BuildError(f"max_bones_per_batch {max_bones_per_batch} is outside "
                         f"1..{MAX_BONES_PER_BATCH_CEILING}")

    o_bones = 64
    o_palette = (o_bones + 12 * nbones + 15) & ~15

    out = bytearray(o_palette + 128 * nbones)

    # -- bone table and matrix palette
    for b in skeleton:
        p = o_bones + 12 * b.index
        out[p] = 0xFF if b.parent < 0 else b.parent
        out[p + 1:p + 12] = b.name.encode("latin-1")[:11].ljust(11, b"\0")
        q = o_palette + 128 * b.index
        out[q:q + 64] = np.asarray(b.local, "<f4").tobytes()
        out[q + 64:q + 128] = np.asarray(b.inverse_bind, "<f4").tobytes()

    o_mesh = len(out)

    # -- batches
    all_pos = []
    batch_blobs = []
    for mesh in meshes:
        pos = np.asarray(mesh["positions"], np.float32)
        nrm = np.asarray(mesh.get("normals") if mesh.get("normals") is not None
                         else np.zeros_like(pos), np.float32)
        uvs = np.asarray(mesh.get("uvs") if mesh.get("uvs") is not None
                         else np.zeros((len(pos), 2)), np.float32)
        joints = np.asarray(mesh["joints"], np.int32)
        if remap is not None:
            joints = remap[np.clip(joints, 0, len(remap) - 1)] if len(remap)                 else np.zeros_like(joints)
        wts = np.asarray(mesh["weights"], np.float32)
        tris = np.asarray(mesh["indices"], np.int32).reshape(-1, 3)
        if not len(tris):
            continue
        mat = mesh["material"]

        wts, pruned = _fit_triangle_palettes(tris, joints, wts,
                                             max_bones_per_batch)
        if pruned and warnings is not None:
            warnings.append(
                f"{pruned} vertex influence(s) dropped: a triangle weighted to "
                f"more than {max_bones_per_batch} bones does not fit a batch "
                f"palette, so its lightest bones were removed")

        # Which bones does each triangle actually use?
        tri_bones = []
        for t in tris:
            s = set()
            for v in t:
                for k in range(wts.shape[1]):
                    if wts[v, k] > 0.0:
                        s.add(int(joints[v, k]))
            tri_bones.append(s or {0})

        for tri_idx, bones in _partition(tri_bones, max_bones_per_batch):
            if not bones:
                bones = [0]
            for b in bones:
                if not 0 <= b < nbones:
                    raise BuildError(f"bone index {b} is outside 0..{nbones - 1}")
            slot_of = {b: i for i, b in enumerate(bones)}

            sel = tris[tri_idx].reshape(-1)          # 3 * k vertex references
            k = len(tri_idx)

            # Re-express each vertex's weights in this batch's palette order.
            nweight = 1
            vw = np.zeros((len(sel), max_bones_per_batch), np.float32)
            for row, v in enumerate(sel):
                for c in range(wts.shape[1]):
                    if wts[v, c] <= 0.0:
                        continue
                    s = slot_of.get(int(joints[v, c]))
                    if s is None:
                        continue
                    vw[row, s] += wts[v, c]
                    nweight = max(nweight, s + 1)
            tot = vw.sum(1, keepdims=True)
            np.divide(vw, tot, out=vw, where=tot > 1e-6)
            vw[tot[:, 0] <= 1e-6, 0] = 1.0
            nweight = min(max(nweight, 1), max_bones_per_batch)

            vertex_block = _encode_vertices(pos[sel], nrm[sel], uvs[sel],
                                            vw, nweight)
            all_pos.append(pos[sel])

            head = bytearray(32)
            struct.pack_into("<I", head, 0x00, VTYPE_FOR_WEIGHTS[nweight])
            struct.pack_into("<I", head, 0x04, 36)          # 32 + 4*1 group
            # +0x08 (next) is filled in below, once every size is known
            struct.pack_into("<H", head, 0x0C, mat.flags)
            struct.pack_into("<H", head, 0x0E, 1)           # one group
            struct.pack_into("<H", head, 0x10, len(sel))
            head[0x12] = mat.subimage
            for i in range(8):
                head[0x13 + i] = bones[i] if i < len(bones) else 0xFF
            head[0x1B] = _vertex_format(nweight).stride
            cmd = struct.pack("<2H", 3, k)                  # n = 3, k triangles
            body = bytes(head) + cmd + vertex_block
            body += b"\0" * (-len(body) % 16)
            batch_blobs.append(body)

    if not batch_blobs:
        raise BuildError("no geometry to write")

    # Each batch's `next` is its own length, so the chain walks straight
    # through and the last one lands on the terminator.
    for blob in batch_blobs:
        b = bytearray(blob)
        struct.pack_into("<I", b, 0x08, len(b))
        out += b

    # Every one of the 1,018 shipped models ends the list with 32 zero bytes
    # and starts the locator table exactly 32 bytes later, which is the
    # `p + 16 <= o30 <= p + 32` that `verify_structs.py` asserts.
    out += bytearray(32)
    o_loc = len(out)

    # -- locator table
    authored = locators is not None
    locs = list(donor.locators if locators is None else locators)
    if len(locs) > 255:
        raise BuildError(f"{len(locs)} locators; the count is a single byte")
    table = bytearray(32)
    table[3] = len(locs)                # n0 = n1 = n2 = 0, n3 = locator count
    for loc in locs:
        # Donor locators go through verbatim: two shipped models (`FIG02G`'s
        # GLGT00, `GRD17D0`'s GRND) name a node one past the end of their own
        # bone table, and rebuilding those has to reproduce them, not fix them.
        if authored and not 0 <= loc.node < nbones:
            raise BuildError(f"locator {loc.name!r} rides node {loc.node}, "
                             f"which is outside 0..{nbones - 1}")
        ent = bytearray(48)
        ent[0] = loc.node
        ent[1:12] = loc.name.encode("latin-1")[:11].ljust(11, b"\0")
        struct.pack_into("<6f", ent, 0x0C, *loc.position, *loc.rotation)
        table += ent
    out += table

    # -- header
    hdr = bytearray(64)
    hdr[0:4] = b"PMD."
    hdr[8] = donor.kind
    hdr[9] = nbones
    struct.pack_into("<H", hdr, 0x0A, 0)                    # MDZ entries
    struct.pack_into("<I", hdr, 0x0C,
                     donor.flags if flags is None else flags)
    if sphere is None:
        p = np.concatenate(all_pos) if all_pos else np.zeros((1, 3), np.float32)
        centre = (p.min(0) + p.max(0)) / 2.0
        radius = float(np.linalg.norm(p - centre, axis=1).max())
        sphere = (tuple(float(x) for x in centre), radius)
    struct.pack_into("<4f", hdr, 0x10, *sphere[0], sphere[1])
    struct.pack_into("<5I", hdr, 0x20,
                     o_bones, o_palette, 0xFFFFFFFF, o_mesh, o_loc)
    out[0:64] = hdr

    # +0x04 is how much memory to allocate, always larger than the blob; the
    # stock margin runs from 1.1x to 1.3x, so take the top of that.
    struct.pack_into("<I", out, 0x04, int(len(out) * 1.35) + 4096)
    return bytes(out)
