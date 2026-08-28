"""Writing an `.ANM` back out.

`anm.py` says where everything is; this puts one together. The layout, with the
two fields the reader never needed filled in from the shipped files:

    +0x00  char[4]  'AMN2'
    +0x04  u32      total file length
    +0x08  u16      frame count
    +0x0A  u8       node count
    +0x0B  u8       flags (0x10 loops)
    +0x0C  u32      0            -- zero in all 379 records on the disc
    +0x10  u32      offset of the node table, 32 in all 379
    +0x14  u32      offset of the rotation section
    +0x18  u32      offset of the translation section
    +0x1C  u32      offset of the scale section

    node, 12 bytes:   u8 parent (0xFF for a root); char[11] name
    rotation key, 10: u16 frame; s16 x, y, z, w    value = s16 / 32766
    vector key,   14: u16 frame; f32 x, y, z       (unaligned by 2)

Each of the four sections is padded up to a 16-byte boundary, and the scale
section's padding is the end of the file -- 602 of the 1,137 sections end
exactly on a boundary and the rest are short by 2 to 14 bytes, never more.

Two details decide whether a rebuilt clip is byte-identical:

  * a track's stored key count **includes** its `0xFFFF` terminator, and that
    terminator repeats the previous key's value exactly -- 2,419 of 2,419
    multi-key tracks on the disc do, byte for byte;
  * a channel that never moves is the terminator *by itself*, count 1, and a
    channel with one real key is that key *plus* a terminator, count 2. Both
    decode to a single value, so `Track.terminator_only` is what tells them
    apart on the way back out.

`from_anm` rebuilds a parsed clip and is checked against every shipped record
by gate G15.
"""

from __future__ import annotations

import struct

import numpy as np

from . import anm as anm_mod

QUAT_MAX = 32766.0          # sub_1B2FF4 multiplies by 1/32766
SECTION_ALIGN = 16


class BuildError(Exception):
    pass


class NodeTracks:
    """One animated node: a name, a parent and three channels.

    A channel is an `anm.Track`, a `(frames, values)` pair, or None for "hold
    the default". Frames are clip frames at 60 Hz.
    """

    __slots__ = ("name", "parent", "rotation", "translation", "scale")

    def __init__(self, name, parent=-1, rotation=None, translation=None,
                 scale=None):
        self.name = name
        self.parent = parent
        self.rotation = rotation
        self.translation = translation
        self.scale = scale

    def __repr__(self):
        return f"<NodeTracks {self.name!r} parent={self.parent}>"


def _channel(ch, ncomp, default):
    """Anything a caller might pass -> (frames int array, values (N, ncomp),
    terminator_only)."""
    if ch is None:
        return (np.zeros(1, np.int32),
                np.array([default], np.float64), True)
    if isinstance(ch, anm_mod.Track):
        v = ch.values.astype(np.float64)
        if ch.magnitude is not None and ncomp == 4:
            # Rotation tracks are normalised on read; put the magnitude back so
            # a non-unit quaternion survives the trip. 142 of the disc's 14,265
            # are not unit and the engine does not normalise them either.
            v = v * np.asarray(ch.magnitude, np.float64)[:, None]
        return (np.asarray(ch.frames, np.int32), v.reshape(len(ch.frames), -1),
                bool(ch.terminator_only))
    frames, values = ch
    frames = np.asarray(frames, np.int32).reshape(-1)
    values = np.asarray(values, np.float64).reshape(len(frames), -1)
    if values.shape[1] != ncomp:
        raise BuildError(f"channel has {values.shape[1]} components, "
                         f"expected {ncomp}")
    if not len(frames):
        return np.zeros(1, np.int32), np.array([default], np.float64), True
    if len(frames) > 1 and (np.diff(frames) <= 0).any():
        order = np.argsort(frames, kind="stable")
        frames, values = frames[order], values[order]
        keep = np.concatenate(([True], np.diff(frames) > 0))
        frames, values = frames[keep], values[keep]
    return frames, values, len(frames) == 1 and frames[0] == 0


def _rot_key(frame, v) -> bytes:
    q = np.clip(np.rint(np.asarray(v, np.float64) * QUAT_MAX), -32768, 32767)
    return struct.pack("<H4h", frame & 0xFFFF, *(int(x) for x in q))


def _vec_key(frame, v) -> bytes:
    return (struct.pack("<H", frame & 0xFFFF)
            + np.asarray(v, "<f4").tobytes())


def _track_bytes(frames, values, terminator_only, rotation: bool) -> bytes:
    key = _rot_key if rotation else _vec_key
    if terminator_only:
        return struct.pack("<H", 1) + key(anm_mod.SENTINEL, values[0])
    out = bytearray(struct.pack("<H", len(frames) + 1))
    for f, v in zip(frames, values):
        if f >= anm_mod.SENTINEL:
            raise BuildError(f"frame {f} collides with the 0xFFFF terminator")
        out += key(int(f), v)
    out += key(anm_mod.SENTINEL, values[-1])     # holds the last value onward
    return bytes(out)


def _pad(buf: bytearray) -> None:
    buf += b"\0" * (-len(buf) % SECTION_ALIGN)


def build(nodes, frame_count: int | None = None, loop: bool = False,
          flags: int | None = None) -> bytes:
    """Assemble an `.ANM` from a list of `NodeTracks` (or `anm.Node`s).

    The node table it writes is the one the caller gives, in order, and that
    order is load-bearing: a `.MPD` blend slot addresses animation nodes **by
    index** (`Anim_BlendEval` -> `sub_1B5B8C`), and so does a `.PMD` locator's
    first byte. Keeping the node table in step with the model's bone table is
    what makes both keep working, which is what `replace.py` arranges.
    """
    nodes = list(nodes)
    if not nodes:
        raise BuildError("a clip needs at least one node")
    if len(nodes) > 255:
        raise BuildError(f"{len(nodes)} nodes; the count is a single byte")

    chans = []
    last_frame = 0
    for n in nodes:
        row = []
        for attr, ncomp, default in (("rotation", 4, (0.0, 0.0, 0.0, 1.0)),
                                     ("translation", 3, (0.0, 0.0, 0.0)),
                                     ("scale", 3, (1.0, 1.0, 1.0))):
            f, v, only = _channel(getattr(n, attr, None), ncomp, default)
            if not only and len(f):
                last_frame = max(last_frame, int(f[-1]))
            row.append((f, v, only))
        chans.append(row)

    if frame_count is None:
        frame_count = last_frame + 1
    if not 0 <= frame_count <= 0xFFFF:
        raise BuildError(f"frame count {frame_count} does not fit in a u16")

    out = bytearray(32)
    out[0:4] = b"AMN2"
    if flags is None:
        flags = anm_mod.LOOP_FLAG if loop else 0
    struct.pack_into("<HBB", out, 8, frame_count, len(nodes), flags & 0xFF)

    s0 = len(out)
    for n in nodes:
        parent = getattr(n, "parent", -1)
        out += bytes([0xFF if parent is None or parent < 0 else parent & 0xFF])
        out += (n.name or "").encode("latin-1")[:11].ljust(11, b"\0")
    _pad(out)

    offsets = [s0]
    for slot, rotation in ((0, True), (1, False), (2, False)):
        offsets.append(len(out))
        for row in chans:
            out += _track_bytes(*row[slot], rotation)
        _pad(out)

    struct.pack_into("<I", out, 4, len(out))
    struct.pack_into("<4I", out, 0x10, *offsets)
    return bytes(out)


def from_anm(a: anm_mod.Anm) -> bytes:
    """Rebuild a parsed clip. Byte-identical to the original -- gate G15."""
    return build(a.nodes, a.frame_count, flags=a.flags)


# -- authoring helpers ------------------------------------------------------

def constant(value, rotation: bool = False) -> anm_mod.Track:
    """A channel that holds one value for the whole clip."""
    v = np.asarray(value, np.float64).reshape(1, -1)
    mag = np.linalg.norm(v, axis=1) if rotation else None
    if rotation:
        v = v / np.where(mag > 1e-8, mag, 1.0)[:, None]
    return anm_mod.Track(np.zeros(1, np.int32), v, True, mag, True)


def from_matrix(local) -> tuple[anm_mod.Track, anm_mod.Track, anm_mod.Track]:
    """A bone's bind matrix as the three constant channels that reproduce it.

    An `.ANM` track carries the node's **absolute** parent-relative transform,
    so a node that should simply sit at its bind pose is its bind local decomposed.
    """
    from .convert import decompose
    t, q, s = decompose(np.asarray(local, np.float64))
    return constant(q, True), constant(t), constant(s)


def tracks_from_matrices(frames, locals_):
    """A sequence of local matrices at `frames` -> (rotation, translation, scale)."""
    from .convert import decompose
    frames = np.asarray(frames, np.int32).reshape(-1)
    q = np.zeros((len(frames), 4), np.float64)
    t = np.zeros((len(frames), 3), np.float64)
    s = np.zeros((len(frames), 3), np.float64)
    prev = None
    for i, m in enumerate(locals_):
        t[i], q[i], s[i] = decompose(np.asarray(m, np.float64))
        # The engine nlerps with a shortest-arc flip (`sub_1B2D3C`), so a sign
        # flip between neighbouring keys is harmless -- but keeping the track
        # continuous makes it readable and costs nothing.
        if prev is not None and float(np.dot(q[i], prev)) < 0.0:
            q[i] = -q[i]
        prev = q[i]
    return ((frames, q), (frames, t), (frames, s))
