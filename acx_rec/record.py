"""The record stream, read the way the engine reads it.

Every `.bin` under `game/cdi` is a chain of 16-byte headers, each followed by a
body.  What a mod cares about is the *payload*: the bytes the engine ends up
with in the resource arena, past the size dword and already inflated if the
record was `DEF.`-wrapped.  That is what the registry's entry points at, and so
that is what a replacement file has to contain.

    +0x00  char[13]  name    "NAME.EXT", NUL-padded
    +0x0D  u8        class   0x00 .PMD/.MDZ/.HIT, 0x01 .PDW/.IMG, 0xFF the rest
    +0x0E  u16       id      resource id, 0x3FFF means "reached by name only"
    +0x10  u32       size    counted from +0x10 inclusive, so payload = size - 4
    +0x14  ...       payload

The chain ends at a 16-byte record named `STED`.

Cross-checked against docs/formats/record-stream.md and the walk in
docs/tools/acxreindex.py, and against the engine's own loader, sub_1D33B4.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

HDR = 16
TERM = b"STED"
RID_DONTCARE = 0x3FFF


class RecordError(Exception):
    pass


class Record:
    __slots__ = ("region", "index", "offset", "head", "body")

    def __init__(self, region, index, offset, head, body):
        self.region = region
        self.index = index
        self.offset = offset
        self.head = bytes(head)
        self.body = bytes(body)

    @property
    def name(self) -> str:
        return self.head[:13].split(b"\0")[0].decode("latin-1")

    @property
    def cls(self) -> int:
        return self.head[13]

    @property
    def rid(self) -> int:
        return struct.unpack_from("<H", self.head, 14)[0]

    @property
    def size(self) -> int:
        """The size dword, which is what the engine registers for a raw
        record -- it counts itself, so it is four more than the payload."""
        return struct.unpack_from("<I", self.body, 0)[0]

    @property
    def compressed(self) -> bool:
        return self.body[4:8] == b"DEF."

    def payload(self) -> bytes:
        """The asset as the engine registers it."""
        if self.compressed:
            csize, dsize = struct.unpack_from("<II", self.body, 8)
            out = zlib.decompress(self.body[0x14:0x14 + csize])
            if len(out) != dsize:
                raise RecordError(
                    f"{self.name}: inflates to {len(out)}, header says {dsize}")
            return out
        return self.body[4:]

    def registered_size(self) -> int:
        """What the engine puts in the entry's size field.

        sub_1D33B4 registers the size dword for a raw record and the inflated
        length for a DEF. one -- the four-byte asymmetry is the engine's, not
        a mistake here."""
        return len(self.payload()) if self.compressed else self.size

    def __repr__(self):
        return (f"<{self.name} rid={self.rid} class=0x{self.cls:02x} "
                f"{len(self.payload()):,}B"
                f"{' zlib' if self.compressed else ''} in {self.region}>")


def walk(data: bytes, region: str = ""):
    """Every record in one region file."""
    out, off, i = [], 0, 0
    while off + HDR <= len(data):
        head = data[off:off + HDR]
        name = head[:13].split(b"\0")[0]
        if not name or name.startswith(TERM):
            break
        if off + HDR + 4 > len(data):
            break
        size = struct.unpack_from("<I", data, off + HDR)[0]
        if size < 4 or off + HDR + size > len(data):
            break
        out.append(Record(region, i, off, head, data[off + HDR:off + HDR + size]))
        off += HDR + size
        i += 1
    return out


def regions(game) -> list[Path]:
    """Every region file in an extracted tree, cdi-relative order."""
    cdi = Path(game) / "cdi"
    if not cdi.is_dir():
        raise RecordError(f"{cdi} is not there -- run tools/cdiextract.py first")
    return sorted(p for p in cdi.rglob("*.bin")
                  if "_raw" not in p.relative_to(cdi).parts)


def iter_records(game):
    """Every record in the tree, as (relative region path, Record)."""
    cdi = Path(game) / "cdi"
    for p in regions(game):
        rel = p.relative_to(cdi).as_posix()
        for r in walk(p.read_bytes(), rel):
            yield rel, r


def find(game, record_name: str):
    """Every region holding a record of this name, case-insensitively.

    Names are not unique across the archive -- MES_400.MES exists once per
    language -- so this returns a list and the caller decides."""
    want = record_name.upper()
    return [(rel, r) for rel, r in iter_records(game) if r.name.upper() == want]
