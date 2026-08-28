"""`.TTL` -- the glyph table that turns `.MES` indices into characters.

`docs/formats/TTL.md` is the reference:

    +0x00  char[4]     '.TTL'
    +0x04  u32         version, 1
    +0x08  u32         count
    +0x0C  u16[count]  Unicode codepoints

The array index is the number a `.MES` stores.  Past `12 + 2*count` the record
carries stale bytes from a longer earlier build -- recognisable as codepoints,
which is exactly why they are a trap.  Stop at `count`.

Seven of these ship, one per language, all named `MES_ALL.TTL`.  English has
198 cells; Japanese 1,358.  **There is no reverse lookup anywhere in the game**,
so writing text means building codepoint -> index here, and a character with no
cell simply cannot be displayed.
"""

from __future__ import annotations

import struct

MAGIC = b".TTL"
HEADER = 12


class TtlError(Exception):
    pass


class Font:
    """One language's glyph table, forwards and backwards."""

    __slots__ = ("version", "codepoints", "_index", "name")

    def __init__(self, version: int, codepoints: list, name: str = ""):
        self.version = version
        self.codepoints = codepoints
        self.name = name
        # First cell wins.  On this disc the mapping is one-to-one -- no
        # codepoint is reachable from two cells -- so this is a true inverse
        # rather than a choice; `duplicates()` says so rather than assuming it.
        self._index = {}
        for i, cp in enumerate(codepoints):
            self._index.setdefault(cp, i)

    # -- reading ----------------------------------------------------------

    @classmethod
    def parse(cls, data: bytes, name: str = "") -> "Font":
        if len(data) < HEADER or data[:4] != MAGIC:
            raise TtlError(f"{name or 'blob'}: not a .TTL ({data[:4]!r})")
        version, count = struct.unpack_from("<II", data, 4)
        need = HEADER + 2 * count
        if need > len(data):
            raise TtlError(f"{name or 'blob'}: count {count} needs {need} "
                           f"bytes, the record is {len(data)}")
        cps = list(struct.unpack_from(f"<{count}H", data, HEADER))
        return cls(version, cps, name)

    def __len__(self):
        return len(self.codepoints)

    def char(self, index: int) -> str:
        if 0 <= index < len(self.codepoints):
            return chr(self.codepoints[index])
        raise TtlError(f"glyph {index} is past the {len(self.codepoints)}-cell "
                       f"table")

    def index(self, ch: str):
        """The cell for one character, or None when the font has no such cell."""
        return self._index.get(ord(ch))

    def has(self, ch: str) -> bool:
        return ord(ch) in self._index

    def missing(self, text: str) -> list:
        """Every character of `text` this font cannot draw, in order, once."""
        out, seen = [], set()
        for ch in text:
            if ch not in seen and not self.has(ch):
                seen.add(ch)
                out.append(ch)
        return out

    def duplicates(self) -> list:
        """Codepoints reachable from more than one cell.

        Empty on every shipped font, which is what makes the inverse safe.  A
        hand-edited table that breaks it still encodes deterministically
        (lowest cell wins), but the result is reported here."""
        seen, dup = set(), []
        for cp in self.codepoints:
            if cp in seen and cp not in dup:
                dup.append(cp)
            seen.add(cp)
        return dup

    # -- writing ----------------------------------------------------------

    def pack(self, tail: bytes = b"") -> bytes:
        """Back to a record payload.

        `tail` is the stale region past the table; the game never reads it, and
        keeping it makes an untouched font round-trip byte for byte."""
        out = bytearray(MAGIC)
        out += struct.pack("<II", self.version, len(self.codepoints))
        out += struct.pack(f"<{len(self.codepoints)}H", *self.codepoints)
        out += tail
        return bytes(out)

    def add(self, ch: str) -> int:
        """Append a cell and return its index.

        The table can grow -- but a cell here is only half of a glyph. The
        other half is the picture in `FTGRAPH0.PRM`, and without it the game
        draws whatever happens to be at that spot in the atlas. So this exists
        for the case where the artwork is being added too, and says as much."""
        if self.has(ch):
            return self._index[ord(ch)]
        self.codepoints.append(ord(ch))
        i = len(self.codepoints) - 1
        self._index[ord(ch)] = i
        return i

    def __repr__(self):
        return f"<Font {self.name or '?'} {len(self.codepoints)} cells>"


#: The seven containers a font ships in, in the order `sub_1201C8` indexes
#: languages (JP EN IT KR SP FR GE).
FONT_REGIONS = {
    "JP": "MAIN/SYS/CM_JP.bin", "EN": "MAIN/SYS/CM_EN.bin",
    "IT": "MAIN/SYS/CM_IT.bin", "KR": "MAIN/SYS/CM_KR.bin",
    "SP": "MAIN/SYS/CM_SP.bin", "FR": "MAIN/SYS/CM_FR.bin",
    "GE": "MAIN/SYS/CM_GE.bin",
}
