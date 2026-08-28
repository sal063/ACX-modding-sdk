"""`.ANM` -- skeletal animation, keyed per named node.

`docs/formats/ANM.md` describes the header and gives up on the key sections:
"the ten-byte stride does not divide the section evenly ... this is the one part
of the format that resisted a clean answer". The answer is that the sections are
not arrays at all.

`sub_1B06D4` (`0x1b06d4`), the clip binder:

    rot   = anm + *(u32 *)(anm + 0x14)
    trans = anm + *(u32 *)(anm + 0x18)
    scale = anm + *(u32 *)(anm + 0x1C)
    for each node, in the order section 0 names them:
        node->rot   = take_track(&rot,   5)      <- each call advances its cursor
        node->trans = take_track(&trans, 7)
        node->scale = take_track(&scale, 7)

and `sub_1B25DC` (`0x1b25dc`), `take_track`:

    count   = *(u16 *)cursor;          /* keys, including the terminator */
    track   = cursor + 2;
    cursor  = track + count * stride * 2;
    if (*(u16 *)track == 0xFFFF) return track;          /* constant channel */
    while (track[0] > t || t >= track[stride]) track += stride;
    return track;

`stride` is in u16 units -- 5 for rotation, 7 for translation and scale. So each
section holds `nodeCount` variable-length tracks packed back to back, each with
its own count word, and padded to 16 bytes at the end of the section.

    rotation key, 10 bytes:  u16 frame;  s16 x, y, z, w    value = s16 / 32766
    vector key,   14 bytes:  u16 frame;  f32 x, y, z       (unaligned)

`sub_1B2FF4` (`0x1b2ff4`) reads four s16 and multiplies by `0.000030518509`,
which is 1/32766 -- that is `ANM.md`'s "0x7FFE is 1.0", from the code rather
than from the shape of the data. `sub_1B3090` (`0x1b3090`) assembles three
floats out of u16 halves, which is why they are stored unaligned and why a
`struct.unpack` at a 4-byte boundary returns noise.

Every track ends with a key whose frame is `0xFFFF`, holding the value from
there on; a channel that never moves is that key alone. Checked over all 474
clips: 14,265 tracks, exactly one terminator each, always last, frames strictly
ascending, and every section consumed to within its 16-byte pad.

Section 0 is **not** "one 0xFF byte then names" as `ANM.md` has it -- it is
`nodeCount` entries of `{u8 parent; char[11] name}`, the same 12-byte record as
a `.PMD` bone table, and the leading 0xFF is the root's parent index. So a clip
carries its own hierarchy. Checked over all 474: every parent is either 0xFF or
in range, every name printable, and 466 of 474 have exactly one root.
"""

from __future__ import annotations

import struct

import numpy as np

ROT_STRIDE = 5      # u16 per rotation key
VEC_STRIDE = 7      # u16 per translation / scale key
SENTINEL = 0xFFFF
QUAT_SCALE = 1.0 / 32766.0
FPS = 60.0          # the clip cursor advances 60 frames per second, both paths

LOOP_FLAG = 0x10    # byte at +0x0B, tested by Anim_AdvanceClip_Array


class Track:
    """One channel of one node: frames plus values, terminator resolved.

    Rotation values are normalised on read and the original magnitudes kept in
    `magnitude`. 142 of the disc's 14,265 rotation tracks are not unit -- all of
    them single-key constant channels, mostly `NZLE00`/`NZLE01` at |q| = 0.871
    in the cutscene actor clips, plus `D0100E01`'s stub node at exactly 0.5.
    Neither `sub_1B2FF4` (the decoder) nor `sub_1B2D3C` (the nlerp) normalises,
    so the engine feeds them onward as they are; glTF and Blender both require
    unit quaternions, so this does not have that option.
    """

    __slots__ = ("frames", "values", "constant", "magnitude", "terminator_only")

    def __init__(self, frames: np.ndarray, values: np.ndarray, constant: bool,
                 magnitude: np.ndarray | None = None,
                 terminator_only: bool = False):
        self.frames = frames        # int32, ascending, terminator dropped
        self.values = values        # (N, 4) quaternion or (N, 3) vector
        self.constant = constant
        self.magnitude = magnitude  # (N,) pre-normalisation |q|, rotation only
        # True when the stored track was the 0xFFFF key by itself. A track with
        # one real key *and* a terminator decodes identically but occupies two
        # keys on disc, and the writer has to be able to tell them apart.
        self.terminator_only = terminator_only

    def __len__(self):
        return len(self.frames)

    def sample(self, t: float) -> np.ndarray:
        """Value at clip frame `t`, with the engine's own interpolation."""
        if self.constant or len(self.frames) == 1:
            return self.values[0]
        i = int(np.searchsorted(self.frames, t, side="right")) - 1
        if i < 0:
            return self.values[0]
        if i >= len(self.frames) - 1:
            return self.values[-1]
        f0, f1 = self.frames[i], self.frames[i + 1]
        a, b = self.values[i], self.values[i + 1]
        u = 0.0 if f1 == f0 else (t - f0) / (f1 - f0)
        if a.shape[0] == 4:
            # sub_1B2D3C: nlerp with a shortest-arc flip, not a slerp.
            w = 1.0 - u
            if float(np.dot(a, b)) < 0.0:
                w = -w
            q = w * a + u * b
            n = np.linalg.norm(q)
            return q / n if n > 1e-8 else q
        return (1.0 - u) * a + u * b

    def __repr__(self):
        return f"<Track {len(self.frames)} keys{' const' if self.constant else ''}>"


class Node:
    __slots__ = ("index", "parent", "name", "rotation", "translation", "scale")

    def __init__(self, index, parent, name):
        self.index = index
        self.parent = parent
        self.name = name
        self.rotation: Track | None = None
        self.translation: Track | None = None
        self.scale: Track | None = None

    def __repr__(self):
        return (f"<Node {self.index} {self.name!r} "
                f"r={len(self.rotation)} t={len(self.translation)} "
                f"s={len(self.scale)}>")


class Anm:
    def __init__(self, name):
        self.name = name
        self.frame_count = 0
        self.flags = 0
        self.nodes: list[Node] = []
        self.section_offsets: tuple[int, int, int, int] = (0, 0, 0, 0)
        # where the walk ended in each key section -- the G3 gate compares
        # these with the next section's offset
        self.section_slack: dict[str, int] = {}

    @property
    def loops(self) -> bool:
        return bool(self.flags & LOOP_FLAG)

    @property
    def duration(self) -> float:
        """Seconds. A clip frame is 1/60 s whatever rate the game runs at."""
        return self.frame_count / FPS

    def node_by_name(self, name: str) -> Node | None:
        u = name.upper()
        for n in self.nodes:
            if n.name.upper() == u:
                return n
        return None

    def __repr__(self):
        return (f"<Anm {self.name} {self.frame_count} frames "
                f"{len(self.nodes)} nodes{' loop' if self.loops else ''}>")


def _finish(frames, values, rotation: bool, terminator_only=False) -> Track:
    f = np.array(frames, np.int32)
    v = np.array(values, np.float64).reshape(len(frames), -1)
    mag = None
    if rotation:
        mag = np.linalg.norm(v, axis=1)
        safe = np.where(mag > 1e-8, mag, 1.0)
        v = v / safe[:, None]
        v[mag <= 1e-8] = (0.0, 0.0, 0.0, 1.0)
    return Track(f, v, len(frames) == 1, mag, terminator_only)


def _read_track(data: bytes, off: int, stride: int,
                default) -> tuple[Track, int]:
    """Returns the track and the offset of the next one."""
    count = struct.unpack_from("<H", data, off)[0]
    base = off + 2
    nxt = base + count * stride * 2
    rotation = stride == ROT_STRIDE

    frames, values = [], []
    for k in range(count):
        q = base + k * stride * 2
        frame = struct.unpack_from("<H", data, q)[0]
        if rotation:
            v = np.array(struct.unpack_from("<4h", data, q + 2),
                         np.float64) * QUAT_SCALE
        else:
            # Unaligned: the engine reads six u16 and pairs them into three
            # floats, so do the same rather than trusting the buffer to sit on
            # a 4-byte boundary.
            halves = struct.unpack_from("<6H", data, q + 2)
            v = np.frombuffer(struct.pack("<6H", *halves),
                              np.float32, 3).astype(np.float64)
        if frame == SENTINEL:
            if not frames:                    # a channel that never moves
                return _finish([0], [v], rotation, True), nxt
            break                             # terminator after real keys
        frames.append(frame)
        values.append(v)

    if not frames:                            # count == 0: no channel at all
        return _finish([0], [default], rotation, True), nxt
    return _finish(frames, values, rotation), nxt


def parse(data: bytes, name: str = "") -> Anm:
    if len(data) < 32 or data[:4] != b"AMN2":
        raise ValueError(f"{name or 'blob'}: not an ANM ({data[:4]!r})")
    a = Anm(name)
    a.frame_count, nnodes, a.flags = struct.unpack_from("<HBB", data, 8)
    s0, s1, s2, s3 = struct.unpack_from("<4I", data, 0x10)
    a.section_offsets = (s0, s1, s2, s3)

    for i in range(nnodes):
        p = s0 + 12 * i
        parent = data[p]
        nm = data[p + 1:p + 12].split(b"\0")[0].decode("latin-1")
        a.nodes.append(Node(i, -1 if parent == 0xFF else parent, nm))

    for section, stride, attr, default in (
            (s1, ROT_STRIDE, "rotation", (0.0, 0.0, 0.0, 1.0)),
            (s2, VEC_STRIDE, "translation", (0.0, 0.0, 0.0)),
            (s3, VEC_STRIDE, "scale", (1.0, 1.0, 1.0))):
        off = section
        for n in a.nodes:
            track, off = _read_track(data, off, stride, default)
            setattr(n, attr, track)
        a.section_slack[attr] = off
    return a
