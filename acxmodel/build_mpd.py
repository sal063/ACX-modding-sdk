"""Writing a `.MPD` back out, and keeping its node ids pointed at the right bones.

`mpd.py` traces the format out of `Anim_BlendEval` (`0x1b1ce8`). The one thing a
writer has to know that a reader does not is what a slot's node ids *are*:

    for (j = 0; j < (signed char)slot[0]; ++j) {
        id  = slot[1 + j];
        if (*(u8 *)(anim->nodeFlags + 48 + id) != 0xFF)
            keep[n++] = id;
    }
    if (!n) continue;                       /* a slot with no live node is skipped */

-- an index into the animation instance's node array, the same array a `.PMD`
locator's first byte indexes (`sub_1B5B8C`). So the ids only mean anything
against a particular `.ANM` node order, and re-authoring a skeleton without
rewriting them silently drives the wrong parts: on the F-22, slot 2 would stop
moving `ELVL` and start moving whatever bone landed at index 2.

`remap` is the fix, and it works on the original bytes rather than on a parsed
model so that the fields nothing here has identified -- all of them zero in the
41 shipped tables, but that is an observation and not a promise -- survive
untouched. A slot whose bones have all gone is left with a node count of zero,
which the loop above skips.

The layout, for completeness:

    +0x00  char[4]  '.MPD'
    +0x04  u32      slot count
    +0x08  u64      0
    +0x10  ...      slots, 116 bytes each, then zero padding

    slot:  u8 nodeCount; u8 nodeIds[7]; f32 initial; f32 rate;
           term[5], 20 bytes each: s8 input; u8 op; u16 0; f32 lo, hi, out0, out1

Every unidentified field is zero in all 41 tables, and every one of them is
`12 mod 16` bytes long. That is not the format: a record is a 16-byte header, a
`u32` length and the payload, and the next record starts on a 16-byte boundary,
so an *uncompressed* asset gets padded until `4 + len` divides 16. `.ANM` files
are `DEF.`-wrapped and so pad to 16 internally instead. `PAD_TO` keeps a rebuilt
table the same length as the one it replaces.
"""

from __future__ import annotations

import struct

from . import mpd as mpd_mod

HEADER = 16
PAD_TO = (16, 12)          # length % 16 == 12; see the module docstring


class BuildError(Exception):
    pass


def _pad(buf: bytearray) -> None:
    m, r = PAD_TO
    buf += b"\0" * ((r - len(buf)) % m)


def build(slots) -> bytes:
    """Assemble a `.MPD` from `mpd.Slot`s. Byte-exact for shipped tables -- G16."""
    out = bytearray(HEADER)
    out[0:4] = b".MPD"
    struct.pack_into("<I", out, 4, len(slots))
    for s in slots:
        if len(s.nodes) > mpd_mod.MAX_NODES:
            raise BuildError(f"slot {s.index} drives {len(s.nodes)} nodes; "
                             f"the id array holds {mpd_mod.MAX_NODES}")
        if len(s.terms) > mpd_mod.MAX_TERMS:
            raise BuildError(f"slot {s.index} has {len(s.terms)} terms; "
                             f"the evaluator reads {mpd_mod.MAX_TERMS}")
        blob = bytearray(mpd_mod.SLOT_SIZE)
        blob[0] = len(s.nodes)
        for k, n in enumerate(s.nodes):
            blob[1 + k] = n & 0xFF
        struct.pack_into("<2f", blob, 8, s.initial, s.rate)
        for j, t in enumerate(s.terms):
            o = 16 + mpd_mod.TERM_SIZE * j
            struct.pack_into("<bB", blob, o, t.input, t.op)
            struct.pack_into("<4f", blob, o + 4, t.lo, t.hi, t.out0, t.out1)
        out += blob
    _pad(out)
    return bytes(out)


def remap(data: bytes, old_names, new_names,
          mapping: dict | None = None) -> tuple[bytes, list[str]]:
    """Point every slot at the same *named* node in a new node order.

    `old_names` is the node order the table was authored against and
    `new_names` the one it is going to. `mapping` is an explicit
    `{old name: new name}` for a rig whose bones are named differently
    altogether, which is the case name matching cannot solve on its own.

    Returns the rewritten bytes and the names that were dropped because the new
    skeleton has nothing that answers to them.
    """
    if data[:4] != b".MPD":
        raise BuildError(f"not an MPD ({data[:4]!r})")
    where = {}
    for i, n in enumerate(new_names):
        where.setdefault((n or "").upper(), i)
    # Second chance for a node the import could not align, and for an explicit
    # mapping the author supplied. Exact spelling still wins.
    from . import names as _names
    loose = {}
    for i, n in enumerate(new_names):
        loose.setdefault(_names.normalise(n), i)
    forced = {(k or "").upper(): v for k, v in (mapping or {}).items()}

    out = bytearray(data)
    count = struct.unpack_from("<I", data, 4)[0]
    lost: list[str] = []
    for i in range(count):
        o = HEADER + mpd_mod.SLOT_SIZE * i
        if o + mpd_mod.SLOT_SIZE > len(out):
            raise BuildError(f"slot {i} runs past the end")
        kept = []
        for k in range(min(out[o], mpd_mod.MAX_NODES)):
            old = out[o + 1 + k]
            name = old_names[old] if old < len(old_names) else None
            new = None
            if name:
                key = name.upper()
                if key in forced:
                    new = where.get((forced[key] or "").upper())
                if new is None:
                    new = where.get(key)
                if new is None:
                    new = loose.get(_names.normalise(name))
            if new is None:
                lost.append(name or f"node{old}")
            else:
                kept.append(new)
        out[o] = len(kept)
        for k in range(mpd_mod.MAX_NODES):
            out[o + 1 + k] = kept[k] if k < len(kept) else 0
    return bytes(out), lost
