"""`.PMD` -- the model format. Skeleton, matrix palette, skinned draw batches.

`docs/formats/PMD.md` is the reference. What is implemented here beyond it comes
from re-reading the two functions that consume a batch, because the document
paraphrases them and the paraphrase loses two details that decide the geometry:

`sub_1E7728` (`0x1e7728`), the primitive walker, has two arms.

    non-indexed:                       indexed (vtype & 0x1800):
        for each (n, k) group:             for each (n, k) group:
            VADDR(vp)                          VADDR(block)   <- never advances
            n==3 ? TRIANGLES(3k)               IADDR(right after the pair)
                 : k x STRIP(n)                n==3 ? TRIANGLES(3k) : k x STRIP(n)
            vp += n * k * stride               skip the inlined index array

So on the non-indexed arm the vertex pointer advances **after every group,
including the `n == 3` one**, and vertices are consumed strictly in order. On
the indexed arm it never advances, so indices are absolute into the batch's
vertex block. Getting the first wrong shifts every group after the first
triangle list; getting the second wrong reads off the end.

`sub_1E745C` (`0x1e745c`) is the strip issuer: `k` separate `PRIM(TRIANGLE_STRIP,
n)` with no `VADDR` between them, which on the GE means they run on consecutively
-- `k` strips of `n` vertices each, back to back. (Its `n` in 4..11 branch is a
display-list `CALL` that issues eight at a time; same primitives, fewer commands.)
"""

from __future__ import annotations

import struct

import numpy as np

# component code -> (numpy type, bytes, scale to float)
_SIGNED = {0: None, 1: ("i1", 1, 1.0 / 128.0), 2: ("i2", 2, 1.0 / 32768.0),
           3: ("f4", 4, 1.0)}
_UNSIGNED = {0: None, 1: ("u1", 1, 1.0 / 128.0), 2: ("u2", 2, 1.0 / 32768.0),
             3: ("f4", 4, 1.0)}
_COLOR = {0: None, 4: ("u2", 2, "5650"), 5: ("u2", 2, "5551"),
          6: ("u2", 2, "4444"), 7: ("u4", 4, "8888")}

# The low nibble of a batch's flag word selects a row of the 20-byte render-state
# table at `0x259ab0`, through `sub_1DB7A0`'s first argument. Read out of the
# image, each row is {blend enable, blend equation, src factor, dst factor,
# alpha-test function}:
#
#   nibble 0 -> row 0 = (0, 0,  2,  3, 6)   blend off, alpha test GREATER 0
#   nibble 1 -> row 2 = (1, 0,  2,  3, 6)   SRC_ALPHA / ONE_MINUS_SRC_ALPHA
#   nibble 2 -> row 1 = (0, 0,  2,  3, 1)   blend off, alpha test ALWAYS
#   nibble 3 -> row 3 = (1, 0, 10, 10, 6)   FIX / FIX, additive
#   nibble 4 -> row 4 = (1, 2, 10, 10, 6)   FIX / FIX, reverse subtract
#   nibble 6,7,8 -> row 3, tinted from byte_277F1C..1E
#
# Note the order: nibble 2 is the *opaque* one and it covers 4,029 of the 6,077
# batches -- the bulk of every model. Nibble 0 is alpha-tested, nibble 1 blended.
BLEND_NAMES = {0: "masked", 1: "blended", 2: "opaque", 3: "additive",
               4: "subtractive", 6: "tint0", 7: "tint1", 8: "tint2"}

#: nibble -> (blend enabled, alpha tested, lit)
BLEND_MODES = {
    0: (False, True, True),
    1: (True, True, True),
    2: (False, False, True),
    3: (True, True, False),
    4: (True, True, False),
    6: (True, True, False),
    7: (True, True, False),
    8: (True, True, False),
}


class VertexFormat:
    """The PSP GE VTYPE word, unpacked into offsets.

    The stride this computes is authoritative; the byte a batch stores at +0x1B
    agrees on all 5,979 non-indexed batches and disagrees on thirteen indexed
    models (`PMD.md`).
    """

    __slots__ = ("vtype", "stride", "nweight", "nmorph", "index_size",
                 "fields", "align")

    def __init__(self, vtype: int):
        self.vtype = vtype
        tex = _UNSIGNED[vtype & 3]
        col = _COLOR[(vtype >> 2) & 7]
        nrm = _SIGNED[(vtype >> 5) & 3]
        pos = _SIGNED[(vtype >> 7) & 3]
        wt = _UNSIGNED[(vtype >> 9) & 3]
        self.index_size = {0: 0, 1: 1, 2: 2, 3: 0}[(vtype >> 11) & 3]
        self.nweight = ((vtype >> 14) & 7) + 1
        self.nmorph = ((vtype >> 18) & 7) + 1

        off = 0
        align = 1
        fields = []

        def add(name, comp, count):
            nonlocal off, align
            if comp is None:
                return
            ty, size, scale = comp
            align = max(align, size)
            off = (off + size - 1) // size * size
            fields.append((name, off, ty, count, scale))
            off += count * size

        add("weight", wt, self.nweight)
        add("uv", tex, 2)
        add("color", col, 1)
        add("normal", nrm, 3)
        add("position", pos, 3)

        self.align = align
        self.stride = ((off + align - 1) // align * align) * self.nmorph
        self.fields = fields

    def dtype(self) -> np.dtype:
        names, formats, offsets = [], [], []
        for name, off, ty, count, _scale in self.fields:
            names.append(name)
            formats.append((ty, (count,)) if count > 1 else ty)
            offsets.append(off)
        return np.dtype({"names": names, "formats": formats,
                         "offsets": offsets, "itemsize": self.stride})

    def has(self, name: str) -> bool:
        return any(f[0] == name for f in self.fields)

    def scale(self, name: str) -> float:
        for f in self.fields:
            if f[0] == name:
                return f[4]
        return 1.0

    def __repr__(self):
        return (f"<VertexFormat {self.vtype:#06x} stride={self.stride} "
                f"weights={self.nweight} idx={self.index_size}>")


class Bone:
    __slots__ = ("index", "parent", "name", "local", "inverse_bind")

    def __init__(self, index, parent, name, local, inverse_bind):
        self.index = index
        self.parent = parent          # -1 for the root
        self.name = name
        self.local = local            # 4x4 row-major, row 3 = translation
        self.inverse_bind = inverse_bind

    def __repr__(self):
        return f"<Bone {self.index} {self.name!r} parent={self.parent}>"


class Locator:
    """A mount point -- gun muzzle, hardpoint, afterburner, vapour source.

    48 bytes: `u8 node; char[11] name; f32 x, y, z; f32 rx, ry, rz`, the angles
    in radians and composed X then Y then Z. `sub_1F0F5C` (by index) and
    `sub_1F10E4` (by name, `str_casecmp`) both build that matrix and **return
    byte 0**, and both callers do the same thing with it:

        n = locator_matrix(model, name, &m);        /* sub_1B5940 */
        p = sub_1B5B8C(obj, n);                     /* (n << 6) + anim->nodes */
        m = m * p;

    -- 64 bytes per matrix into the animation instance's array of node world
    matrices. So byte 0 is **which node the mount rides on**, not a class or a
    kind. It reads as one because 1,308 of the disc's 1,551 locators sit on node
    0, the body. `FIG30P.PMD` is the one that gives it away: `ABE00` is 8 and
    `ABE01` is 9, which are `VCTL` and `VCTR`, its thrust-vectoring nozzles, and
    `VP00`/`VP01` are 10 and 11, `VPL`/`VPR`. 1,549 of 1,551 are in range for
    their own bone table; the two that are not (`FIG02G`'s `GLGT00`, `GRD17D0`'s
    `GRND`) are off by exactly one and are authoring slips in the shipped data.
    """

    __slots__ = ("index", "node", "name", "position", "rotation")

    def __init__(self, index, node, name, position, rotation):
        self.index = index
        self.node = node              # bone / animation node it hangs off
        self.name = name
        self.position = position      # (x, y, z)
        self.rotation = rotation      # (rx, ry, rz) radians, applied X then Y then Z

    @property
    def kind(self) -> int:
        """What `node` was called before `sub_1B5B8C` was read."""
        return self.node

    def matrix(self) -> np.ndarray:
        rx, ry, rz = self.rotation
        m = _rot_x(rx) @ _rot_y(ry) @ _rot_z(rz)
        m[3, :3] = self.position
        return m

    def __repr__(self):
        return f"<Locator {self.name!r} node={self.node} at {self.position}>"


class Material:
    __slots__ = ("flags", "subimage")

    def __init__(self, flags: int, subimage: int):
        self.flags = flags
        self.subimage = subimage

    @property
    def blend(self) -> int:
        return self.flags & 0x000F

    @property
    def envmap(self) -> int:
        """0 = none. 0x20 uses EFF_REF1 (rid 506), anything else EFF_REF0 (507)."""
        return self.flags & 0x00F0

    @property
    def envmap_rid(self) -> int | None:
        e = self.envmap
        if not e:
            return None
        return 506 if e == 0x20 else 507

    @property
    def blended(self) -> bool:
        """GE blending enabled -- row 0 of the table at 0x259ab0."""
        return BLEND_MODES.get(self.blend, (False, True, True))[0]

    @property
    def alpha_tested(self) -> bool:
        """Alpha test is GREATER 0 rather than ALWAYS."""
        return BLEND_MODES.get(self.blend, (False, True, True))[1]

    @property
    def unlit(self) -> bool:
        if self.flags & 0x0100:
            return True
        return not BLEND_MODES.get(self.blend, (False, True, True))[2]

    @property
    def tinted(self) -> bool:
        return self.blend in (6, 7, 8)

    @property
    def conditional(self) -> bool:
        """Drawn only when the object's state word carries 0x400 too."""
        return bool(self.flags & 0x0400)

    def key(self):
        return (self.flags, self.subimage)

    def name(self) -> str:
        n = f"{BLEND_NAMES.get(self.blend, f'blend{self.blend}')}_tex{self.subimage}"
        if self.envmap:
            n += f"_env{self.envmap:02x}"
        if self.flags & 0x0100:
            n += "_forceunlit"
        if self.conditional:
            n += "_cond"
        return n

    def __repr__(self):
        return f"<Material {self.flags:#06x} sub={self.subimage}>"


class Batch:
    """One draw batch: a vertex block, a primitive stream and up to 8 bones."""

    __slots__ = ("offset", "fmt", "material", "bones", "stored_stride",
                 "groups", "authored_count", "vertices", "indices", "next_off")

    def __init__(self, offset, fmt, material, bones, stored_stride,
                 groups, authored_count, vertices, indices):
        self.offset = offset
        self.fmt = fmt
        self.material = material
        self.bones = bones                # palette indices, len 1..8
        self.stored_stride = stored_stride
        self.groups = groups              # [(n, k, index_array_or_None)]
        self.authored_count = authored_count
        self.vertices = vertices          # structured ndarray
        self.indices = indices            # ndarray (T,3) into `vertices`

    @property
    def indexed(self) -> bool:
        return self.fmt.index_size != 0

    def positions(self) -> np.ndarray:
        p = self.vertices["position"].astype(np.float32)
        s = self.fmt.scale("position")
        return p * s if s != 1.0 else p

    def normals(self) -> np.ndarray | None:
        if not self.fmt.has("normal"):
            return None
        n = self.vertices["normal"].astype(np.float32) * self.fmt.scale("normal")
        ln = np.linalg.norm(n, axis=1, keepdims=True)
        np.divide(n, ln, out=n, where=ln > 1e-8)
        return n

    def uvs(self) -> np.ndarray | None:
        if not self.fmt.has("uv"):
            return None
        uv = self.vertices["uv"].astype(np.float32)
        s = self.fmt.scale("uv")
        return uv * s if s != 1.0 else uv

    def weights(self) -> np.ndarray:
        """(V, nweight) float32, normalised. 0x80 is 1.0."""
        if not self.fmt.has("weight"):
            w = np.zeros((len(self.vertices), 1), np.float32)
            w[:, 0] = 1.0
            return w
        w = self.vertices["weight"].astype(np.float32)
        if w.ndim == 1:
            w = w[:, None]
        w = w * self.fmt.scale("weight")
        total = w.sum(axis=1, keepdims=True)
        np.divide(w, total, out=w, where=total > 1e-6)
        w[total[:, 0] <= 1e-6, 0] = 1.0
        return w

    def __repr__(self):
        return (f"<Batch @{self.offset:#x} {self.fmt.vtype:#06x} "
                f"{len(self.vertices)}v {len(self.indices)}t "
                f"bones={self.bones}>")


class Pmd:
    def __init__(self, name):
        self.name = name
        self.kind = 0
        self.flags = 0
        self.sphere_centre = (0.0, 0.0, 0.0)
        self.sphere_radius = 0.0
        self.bones: list[Bone] = []
        self.batches: list[Batch] = []
        self.locators: list[Locator] = []
        self.locator_counts = (0, 0, 0, 0)

    def bone_by_name(self, name: str) -> Bone | None:
        u = name.upper()
        for b in self.bones:
            if b.name.upper() == u:
                return b
        return None

    def world_bind(self) -> list[np.ndarray]:
        """Each bone's local bind matrix accumulated down the parent chain."""
        out: list[np.ndarray] = []
        for b in self.bones:
            m = b.local.copy()
            if b.parent >= 0:
                m = m @ out[b.parent]
            out.append(m)
        return out

    def __repr__(self):
        return (f"<Pmd {self.name} {len(self.bones)} bones "
                f"{len(self.batches)} batches>")


def _rot_x(a):
    c, s = np.cos(a), np.sin(a)
    return np.array([[1, 0, 0, 0], [0, c, s, 0], [0, -s, c, 0], [0, 0, 0, 1]],
                    np.float64)


def _rot_y(a):
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, 0, -s, 0], [0, 1, 0, 0], [s, 0, c, 0], [0, 0, 0, 1]],
                    np.float64)


# All three are row-vector rotations: v' = v * R.
def _rot_z(a):
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, s, 0, 0], [-s, c, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
                    np.float64)


def euler_xyz(m: np.ndarray) -> tuple[float, float, float]:
    """The inverse of `Locator.matrix`: recover (rx, ry, rz) from Rx*Ry*Rz.

    Multiplying the three out in the row-vector convention gives

        row0 = ( cy*cz,              cy*sz,             -sy   )
        row1 = ( sx*sy*cz - cx*sz,   sx*sy*sz + cx*cz,   sx*cy)
        row2 = ( cx*sy*cz + sx*sz,   cx*sy*sz - sx*cz,   cx*cy)

    so `sy` is `-m[0][2]` outright, and the other two come out of the pairs that
    share a `cy`. When `cy` is zero those pairs vanish; the fallback pins `rz`
    at zero and takes `rx` from row 1, which is the usual gimbal convention.
    """
    m = np.asarray(m, np.float64)
    sy = float(np.clip(-m[0, 2], -1.0, 1.0))
    cy = float(np.hypot(m[0, 0], m[0, 1]))
    ry = float(np.arctan2(sy, cy))
    if cy > 1e-7:
        rx = float(np.arctan2(m[1, 2], m[2, 2]))
        rz = float(np.arctan2(m[0, 1], m[0, 0]))
    else:
        rx = float(np.arctan2(m[1, 0] * sy, m[1, 1]))
        rz = 0.0
    return rx, ry, rz


def _strip_triangles(base: int, n: int, k: int) -> list[tuple[int, int, int]]:
    """`k` triangle strips of `n` vertices, consumed back to back from `base`."""
    tris = []
    for s in range(k):
        o = base + s * n
        for i in range(n - 2):
            if i & 1:
                tris.append((o + i + 1, o + i, o + i + 2))
            else:
                tris.append((o + i, o + i + 1, o + i + 2))
    return tris


def _strip_triangles_indexed(idx, n: int, k: int) -> list[tuple[int, int, int]]:
    tris = []
    for s in range(k):
        o = s * n
        for i in range(n - 2):
            a, b, c = idx[o + i], idx[o + i + 1], idx[o + i + 2]
            tris.append((b, a, c) if (i & 1) else (a, b, c))
    return tris


def parse(data: bytes, name: str = "") -> Pmd:
    if len(data) < 64 or data[:4] != b"PMD.":
        raise ValueError(f"{name or 'blob'}: not a PMD ({data[:4]!r})")
    m = Pmd(name)
    m.kind = data[8]
    nbones = data[9]
    m.flags = struct.unpack_from("<I", data, 0x0C)[0]
    cx, cy, cz, r = struct.unpack_from("<4f", data, 0x10)
    m.sphere_centre = (cx, cy, cz)
    m.sphere_radius = r
    o_bones, o_palette, _minus1, o_mesh, o_loc = struct.unpack_from("<5I", data, 0x20)

    # -- skeleton: 12 bytes each, {u8 parent; char[11] name}
    for i in range(nbones):
        p = o_bones + 12 * i
        parent = data[p]
        nm = data[p + 1:p + 12].split(b"\0")[0].decode("latin-1")
        q = o_palette + 128 * i
        local = np.frombuffer(data, np.float32, 16, q).reshape(4, 4).astype(np.float64)
        inv = np.frombuffer(data, np.float32, 16, q + 64).reshape(4, 4).astype(np.float64)
        m.bones.append(Bone(i, -1 if parent == 0xFF else parent, nm, local, inv))

    # -- mesh batches: a singly linked list ending at the locator table
    p = o_mesh
    while p + 32 <= len(data):
        vtype, voff, nxt = struct.unpack_from("<3I", data, p)
        if voff == 0:
            break
        flags, ngroups, authored = struct.unpack_from("<3H", data, p + 0x0C)
        subimage = data[p + 0x12]
        bones = []
        for i in range(8):
            b = data[p + 0x13 + i]
            if b == 0xFF:
                break
            bones.append(b)
        stored_stride = data[p + 0x1B]

        fmt = VertexFormat(vtype)
        groups = []
        q = p + 32
        total = 0
        tris: list[tuple[int, int, int]] = []

        if fmt.index_size:
            for _ in range(ngroups):
                n, k = struct.unpack_from("<2H", data, q)
                q += 4
                count = n * k
                if fmt.index_size == 1:
                    idx = np.frombuffer(data, np.uint8, count, q).astype(np.int32)
                    q += count + (count & 1)
                else:
                    idx = np.frombuffer(data, np.uint16, count, q).astype(np.int32)
                    q += 2 * count
                groups.append((n, k, idx))
                if n == 3:
                    for t in range(k):
                        tris.append((int(idx[3 * t]), int(idx[3 * t + 1]),
                                     int(idx[3 * t + 2])))
                elif n > 2:
                    tris.extend(_strip_triangles_indexed(idx, n, k))
                total = max(total, int(idx.max()) + 1 if count else 0)
            nverts = total
        else:
            for _ in range(ngroups):
                n, k = struct.unpack_from("<2H", data, q)
                q += 4
                groups.append((n, k, None))
                if n == 3:
                    for t in range(k):
                        tris.append((total + 3 * t, total + 3 * t + 1,
                                     total + 3 * t + 2))
                elif n > 2:
                    tris.extend(_strip_triangles(total, n, k))
                total += n * k
            nverts = total

        vbase = p + voff
        raw = data[vbase: vbase + nverts * fmt.stride]
        if len(raw) < nverts * fmt.stride:
            raise ValueError(f"{name}: batch at {p:#x} vertex block is short "
                             f"({len(raw)} of {nverts * fmt.stride})")
        verts = np.frombuffer(raw, fmt.dtype(), nverts)

        m.batches.append(Batch(
            p, fmt, Material(flags, subimage), bones, stored_stride, groups,
            authored,
            verts,
            np.array(tris, np.int32).reshape(-1, 3) if tris
            else np.zeros((0, 3), np.int32)))

        if nxt == 0:
            break
        p += nxt

    # -- locators
    n0, n1, n2, n3 = data[o_loc], data[o_loc + 1], data[o_loc + 2], data[o_loc + 3]
    m.locator_counts = (n0, n1, n2, n3)
    base = o_loc + 32 + 32 * n0 + 32 * n1 + 32 * n2
    for i in range(n3):
        q = base + 48 * i
        node = data[q]
        nm = data[q + 1:q + 12].split(b"\0")[0].decode("latin-1")
        px, py, pz, rx, ry, rz = struct.unpack_from("<6f", data, q + 0x0C)
        m.locators.append(Locator(i, node, nm, (px, py, pz), (rx, ry, rz)))

    return m
