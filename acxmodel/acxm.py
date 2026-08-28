"""`.acxm` -- a model-replacement mod, in one file.

The point of the format is that sharing a mod should be sending one file, and
installing it should be dropping that file in a folder. Everything needed to
put the asset into the game is inside: which record it replaces, which region
that record lives in, and the bytes.

It deliberately does *not* store an archive offset. The applier finds the
record by walking the region's chain by name, so a `.acxm` keeps working on a
tree that has already been modded, reindexed or re-extracted.

    +0x00  char[4]  'ACXM'
    +0x04  u32      format version, 1
    +0x08  u32      entry count
    +0x0C  u32      offset to the entry directory
    +0x10  u32      offset to the metadata
    +0x14  u32      metadata length, UTF-8 JSON
    +0x18  u32      flags, 0
    +0x1C  ...      zero to +0x40

    entry, 320 bytes:
    +0x000  char[256]  region, '/' separated, relative to cdi/
    +0x100  char[16]   record name, e.g. "FIG02P.PMD"
    +0x110  u32        offset of the payload in this file
    +0x114  u32        stored length (deflated)
    +0x118  u32        inflated length
    +0x11C  u32        crc32 of the inflated payload
    +0x120  u8         1 if the record should be DEF.-wrapped in the archive
    +0x121  ...        zero to +0x140

The payload is the asset as the game registers it -- an inflated `.PMD` or
`.PDW` -- not a record body. The applier builds the record around it, so the
`DEF.` wrapper, the length word and the 16-byte padding are its business.
"""

from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

MAGIC = b"ACXM"
VERSION = 1
HEADER = 64
ENTRY = 320


class AcxmError(Exception):
    pass


class Entry:
    __slots__ = ("region", "record", "payload", "compress")

    def __init__(self, region: str, record: str, payload: bytes,
                 compress: bool = True):
        self.region = region.replace("\\", "/")
        self.record = record.upper()
        self.payload = payload
        self.compress = compress

    def __repr__(self):
        return (f"<Entry {self.record} in {self.region} "
                f"{len(self.payload):,} bytes>")


class Mod:
    def __init__(self, info: dict, entries: list[Entry], path=None):
        self.info = info
        self.entries = entries
        self.path = path

    @property
    def name(self) -> str:
        return self.info.get("name") or (
            Path(self.path).stem if self.path else "unnamed")

    @property
    def author(self) -> str:
        return self.info.get("author", "")

    def __repr__(self):
        return f"<Mod {self.name!r} {len(self.entries)} record(s)>"


def _cstr(b: bytes) -> str:
    return b.split(b"\0")[0].decode("utf-8", "replace")


def write(path, entries: list[Entry], info: dict | None = None) -> None:
    info = dict(info or {})
    info.setdefault("format", "acxm")
    info.setdefault("version", VERSION)
    meta = json.dumps(info, indent=1).encode("utf-8")

    dir_off = HEADER
    data_off = dir_off + ENTRY * len(entries)
    blobs, offs = [], []
    cur = data_off
    for e in entries:
        z = zlib.compress(e.payload, 9)
        offs.append(cur)
        blobs.append(z)
        cur += len(z)
    info_off = cur

    out = bytearray(HEADER)
    out[0:4] = MAGIC
    struct.pack_into("<6I", out, 4, VERSION, len(entries), dir_off,
                     info_off, len(meta), 0)

    for e, off, z in zip(entries, offs, blobs):
        ent = bytearray(ENTRY)
        region = e.region.encode("utf-8")
        record = e.record.encode("latin-1")
        if len(region) > 255:
            raise AcxmError(f"region path too long: {e.region}")
        if len(record) > 15:
            raise AcxmError(f"record name too long: {e.record}")
        ent[0:len(region)] = region
        ent[0x100:0x100 + len(record)] = record
        struct.pack_into("<4I", ent, 0x110, off, len(z), len(e.payload),
                         zlib.crc32(e.payload) & 0xFFFFFFFF)
        ent[0x120] = 1 if e.compress else 0
        out += ent
    for z in blobs:
        out += z
    out += meta
    Path(path).write_bytes(bytes(out))


def read(path) -> Mod:
    path = Path(path)
    blob = path.read_bytes()
    if len(blob) < HEADER or blob[:4] != MAGIC:
        raise AcxmError(f"{path.name}: not an .acxm file")
    version, count, dir_off, info_off, info_len, _flags = \
        struct.unpack_from("<6I", blob, 4)
    if version != VERSION:
        raise AcxmError(f"{path.name}: format version {version}, this build "
                        f"understands {VERSION}")
    info = {}
    if info_len:
        try:
            info = json.loads(blob[info_off:info_off + info_len].decode("utf-8"))
        except ValueError:
            info = {}

    entries = []
    for i in range(count):
        o = dir_off + ENTRY * i
        if o + ENTRY > len(blob):
            raise AcxmError(f"{path.name}: entry {i} runs past the end")
        region = _cstr(blob[o:o + 256])
        record = _cstr(blob[o + 0x100:o + 0x110])
        data_off, stored, inflated, crc = struct.unpack_from("<4I", blob, o + 0x110)
        compress = bool(blob[o + 0x120])
        z = blob[data_off:data_off + stored]
        try:
            payload = zlib.decompress(z)
        except zlib.error as e:
            raise AcxmError(f"{path.name}: {record} will not inflate ({e})")
        if len(payload) != inflated:
            raise AcxmError(f"{path.name}: {record} inflates to {len(payload)}, "
                            f"the directory says {inflated}")
        if (zlib.crc32(payload) & 0xFFFFFFFF) != crc:
            raise AcxmError(f"{path.name}: {record} fails its checksum")
        entries.append(Entry(region, record, payload, compress))
    return Mod(info, entries, path)
