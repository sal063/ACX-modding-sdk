"""`.MPD` -- the control-surface animation blend table.

`docs/formats/MPD.md` calls these "model part descriptors" and guesses they are
"positions and radii hung off the airframe -- engine exhaust anchors, contrail
origins, damage-smoke points". They are not. It also says the entry sizes are
unresolved, that reading kind 1 as 16 bytes "leaves 308 of the 628 slots ending
on a non-zero byte", and that the sizes should be re-derived from the EBOOT
rather than from the data. Doing that resolves it completely.

`Anim_BlendEval` (`0x1b1ce8`) is the only consumer, reached from `sub_4D71C`
(`0x4d71c`), which builds the name `FIG%02d.MPD`, resolves it, and hands the
handle straight to the blender along with the aircraft's control inputs:

    Anim_BlendEval(obj + 80, mpd, roll, pitch, yaw, in3, in4, state)

and the blender walks it:

    count = *(u32 *)(mpd + 4)
    for i in range(count):
        slot = mpd + 16 + 116 * i
        for j in range(5):
            term = slot + 16 + 20 * j
            ...
    16 + 5 * 20 == 116

which is exactly the 116-byte slot the document measured but could not divide.

So a slot is: which bones it drives, how fast they move, and up to five terms
that map a control input through a range onto an output range, combined with a
small opcode set. The "kind" byte at the start of a slot is a **node count**,
and the byte after it that "runs 1 to 16" is the first **node id** -- which is
why those two readings looked like a tagged union.
"""

from __future__ import annotations

import struct

SLOT_SIZE = 116
TERM_SIZE = 20
MAX_TERMS = 5
MAX_NODES = 7          # ids live in slot+1 .. slot+7, before the two floats

#: `Anim_BlendEval`'s input vector. Index 0 is a hardwired 0.0; 1..6 are the
#: arguments `sub_4D71C` passes, which are the replayed control state.
#:
#: Inputs 1 and 3 are recentred as `(v - 50) / 50` into `flt_287AB8` and
#: `flt_287ABC`, so both are stick axes running 0..100 about a neutral of 50.
#: Which is which comes from the shipped rules rather than from the code:
#: `FIG02.MPD` drives ELVL and ELVR from input 1 with the *same* mapping and
#: from input 3 with *opposite* mappings ([100..0] against [0..100]). Common
#: mode on a stabilator pair is pitch; differential is roll. The rudders take
#: input 2 identically on both sides, which is yaw.
#:
#: Input 6 is an s16 and every rule that uses it does so as a `scale` over
#: [1000..2000] onto [100..20] -- authority falling to a fifth as it rises.
#: That is airspeed reducing control deflection; the name is inferred from the
#: range and the effect, not traced to a writer.
INPUTS = {0: "zero", 1: "pitch", 2: "yaw", 3: "roll", 4: "input4",
          5: "input5", 6: "speed"}

#: The combine opcode at term+1. 0 ends the term list.
OPS = {0: "end", 1: "set", 2: "add", 3: "scale", 4: "max", 5: "min",
       6: "furthest"}


class Term:
    """One blend term: map an input through [lo, hi] onto [out0, out1]."""

    __slots__ = ("input", "op", "lo", "hi", "out0", "out1")

    def __init__(self, input_, op, lo, hi, out0, out1):
        self.input = input_
        self.op = op
        self.lo = lo
        self.hi = hi
        self.out0 = out0
        self.out1 = out1

    @property
    def op_name(self) -> str:
        return OPS.get(self.op, f"op{self.op}")

    @property
    def input_name(self) -> str:
        return INPUTS.get(self.input, f"in{self.input}")

    def evaluate(self, inputs) -> float:
        v = inputs[self.input] if 0 <= self.input < len(inputs) else 0.0
        t = 0.0 if self.hi == self.lo else (v - self.lo) / (self.hi - self.lo)
        t = min(max(t, 0.0), 1.0)
        return min(max((self.out0 + (self.out1 - self.out0) * t) * 0.01, 0.0), 1.0)

    def __repr__(self):
        return (f"<Term {self.op_name} {self.input_name} "
                f"[{self.lo:g}..{self.hi:g}] -> [{self.out0:g}..{self.out1:g}]>")


class Slot:
    __slots__ = ("index", "nodes", "initial", "rate", "terms")

    def __init__(self, index, nodes, initial, rate, terms):
        self.index = index
        self.nodes = nodes        # animation node ids this slot drives
        self.initial = initial    # slot+8,  x0.01 -> the starting value
        self.rate = rate          # slot+12, multiplied by the frame delta
        self.terms = terms

    def evaluate(self, inputs) -> float:
        """The blended 0..1 value, following `Anim_BlendEval` exactly."""
        acc = base = self.initial * 0.01
        for t in self.terms:
            v = t.evaluate(inputs)
            if t.op == 1:
                acc = v
            elif t.op == 2:
                acc = acc + (v - base)
            elif t.op == 3:
                acc = (acc - base) * v + base
            elif t.op == 4:
                acc = max(acc, v)
            elif t.op == 5:
                acc = min(acc, v)
            elif t.op == 6:
                if abs(acc - 0.5) < abs(v - 0.5):
                    acc = v
        return min(max(acc, 0.0), 1.0) * 0.99

    def __repr__(self):
        return (f"<Slot {self.index} nodes={self.nodes} init={self.initial:g} "
                f"rate={self.rate:g} {len(self.terms)} terms>")


class Mpd:
    def __init__(self, name, slots):
        self.name = name
        self.slots = slots

    def __len__(self):
        return len(self.slots)

    def __getitem__(self, i):
        return self.slots[i]

    def __repr__(self):
        return f"<Mpd {self.name} {len(self.slots)} slots>"


def parse(data: bytes, name: str = "") -> Mpd:
    if len(data) < 16 or data[:4] != b".MPD":
        raise ValueError(f"{name or 'blob'}: not an MPD ({data[:4]!r})")
    count = struct.unpack_from("<I", data, 4)[0]
    slots = []
    for i in range(count):
        o = 16 + SLOT_SIZE * i
        if o + SLOT_SIZE > len(data):
            raise ValueError(f"{name}: slot {i} runs past the end")
        nnodes = data[o]
        nodes = [data[o + 1 + k] for k in range(min(nnodes, MAX_NODES))]
        initial, rate = struct.unpack_from("<2f", data, o + 8)
        terms = []
        for j in range(MAX_TERMS):
            t = o + 16 + TERM_SIZE * j
            src = struct.unpack_from("<b", data, t)[0]
            op = data[t + 1]
            if op == 0:                     # `if (!BYTE1(...)) break;`
                break
            lo, hi, out0, out1 = struct.unpack_from("<4f", data, t + 4)
            terms.append(Term(src, op, lo, hi, out0, out1))
        slots.append(Slot(i, nodes, initial, rate, terms))
    return Mpd(name, slots)
