"""Reading assets out of an extracted `game/cdi` tree.

The record layer is documented in `docs/formats/record-stream.md` and the `DEF.`
wrapper in `docs/formats/def-compression.md`; this module is those two plus an
index, so that a caller can say `ar.get("FIG02P.PMD")` and get inflated bytes.

`docs/acx.py` walks the same records and is what the two verifiers use. It is
deliberately left alone -- it is a probe helper with no index and no caching,
and `verify_formats.py` depends on its exact behaviour.

Names are matched case-insensitively, because the engine's own lookup is:
`CDI_FindFolderIndex` (`0x1d2d78`) compares with `str_casecmp`. The disc mixes
`FIG02P.PMD` and `fig02p.pmd` freely -- `sub_69F34` builds lowercase names and
finds uppercase records.
"""

from __future__ import annotations

import json
import os
import struct
import zlib
from pathlib import Path

RID_DONTCARE = 0x3FFF
CLASSES = (0x00, 0x01, 0xFF)
_NAMEOK = frozenset(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-.")

CACHE_NAME = ".acxmodel-index.json"
CACHE_VERSION = 2


class ArchiveError(Exception):
    pass


def _name13(b: bytes) -> str | None:
    n = b[:13]
    if b"\0" in n:
        n = n[:n.index(b"\0")]
    if not n or any(c not in _NAMEOK for c in n):
        return None
    return n.decode("ascii")


def _is_header(d: bytes, off: int) -> bool:
    if off + 16 > len(d):
        return False
    nm = _name13(d[off:off + 13])
    if nm is None or "." not in nm:
        return False
    stem, _, ext = nm.rpartition(".")
    if not stem or not (1 <= len(ext) <= 3):
        return False
    return d[off + 13] in CLASSES


def records(d: bytes, base: int = 0):
    """Yield (offset, name, class, resource id, length). length 0 = no payload."""
    off = base
    end = len(d)
    while off + 16 <= end:
        if not _is_header(d, off):
            return
        nm = _name13(d[off:off + 13])
        cls = d[off + 13]
        rid = struct.unpack_from("<H", d, off + 14)[0]
        if off + 20 > end or _is_header(d, off + 16):
            yield off, nm, cls, rid, 0
            off += 16
            continue
        ln = struct.unpack_from("<I", d, off + 16)[0]
        if ln < 4 or off + 16 + ln > end:
            return
        yield off, nm, cls, rid, ln
        off += 16 + ln


def undef(payload: bytes) -> bytes:
    """Inflate a `DEF.` block, or pass the bytes through unchanged."""
    if len(payload) >= 16 and payload[:4] == b"DEF.":
        csize, dsize = struct.unpack_from("<II", payload, 4)
        out = zlib.decompress(payload[16:16 + csize])
        if dsize and len(out) != dsize:
            raise ArchiveError(
                f"DEF. declares {dsize} bytes, inflated to {len(out)}")
        return out
    return payload


class Entry:
    """One record, located but not yet read."""

    __slots__ = ("name", "region", "offset", "length", "cls", "rid")

    def __init__(self, name, region, offset, length, cls, rid):
        self.name = name
        self.region = region
        self.offset = offset
        self.length = length
        self.cls = cls
        self.rid = rid

    @property
    def stem(self) -> str:
        return self.name.rpartition(".")[0]

    @property
    def ext(self) -> str:
        return self.name.rpartition(".")[2].upper()

    def __repr__(self):
        return f"<Entry {self.name} in {self.region} rid={self.rid}>"


class Archive:
    """An index over `game/cdi`.

    Building it means reading every `.bin` header chain once -- about 350 MB and
    a couple of seconds. The result is cached beside the tree as
    `.acxmodel-index.json`, keyed by each region's size and mtime, so only the
    first run pays for it. Pass `cache=False` to skip that.
    """

    def __init__(self, root, cache: bool = True, stock: bool = False):
        root = Path(root)
        # Accept `game`, `game/cdi`, or the repo root with a `game` in it.
        for cand in (root / "cdi", root, root / "game" / "cdi"):
            if (cand / "cdi.manifest").is_file() or (cand / "_raw").is_dir():
                root = cand
                break
        else:
            raise ArchiveError(
                f"{root} does not look like an extracted cdi tree "
                f"(no cdi.manifest, no _raw/). Run tools/cdiextract.py first.")
        self.root = root
        self._blobs: dict[str, bytes] = {}
        self._cooked: dict[tuple[str, int], bytes] = {}
        self.by_name: dict[str, list[Entry]] = {}
        self.by_rid: dict[int, Entry] = {}
        self.entries: list[Entry] = []
        self.backups = self._find_backups() if stock else {}
        self.modded = sorted(self.backups)
        self._load(cache and not self.backups)

    def _find_backups(self) -> dict[str, Path]:
        """Regions `acxmods.py` has a pristine copy of, if any mod is installed.

        Authoring against a modded tree compounds: the donor for a replacement
        is meant to be the aircraft as it shipped, and if the last mod is still
        applied then the "original" bone names, mount points and clips are that
        mod's, not the game's. Then a second pass inherits the first one's
        damage and there is nothing on screen to say so. `stock=True` reads
        through to the backups instead.
        """
        out: dict[str, Path] = {}
        for base in (self.root.parent / "mods" / ".originals",
                     self.root / "mods" / ".originals"):
            if not base.is_dir():
                continue
            for b in base.iterdir():
                if b.is_file():
                    out[b.name.replace("__", "/")] = b
            break
        return out

    # -- index ------------------------------------------------------------

    def _regions(self):
        for dp, _dn, fn in os.walk(self.root):
            for f in sorted(fn):
                if not f.endswith(".bin"):
                    continue
                p = Path(dp) / f
                rel = str(p.relative_to(self.root)).replace("\\", "/")
                if rel.startswith("_raw"):
                    continue
                yield rel, self.backups.get(rel, p)

    def _load(self, cache: bool):
        stamp = {}
        regions = list(self._regions())
        for rel, p in regions:
            st = p.stat()
            stamp[rel] = [st.st_size, int(st.st_mtime)]

        cpath = self.root / CACHE_NAME
        if cache and cpath.is_file():
            try:
                blob = json.loads(cpath.read_text("utf-8"))
                if blob.get("version") == CACHE_VERSION and blob["stamp"] == stamp:
                    self._adopt(blob["entries"])
                    return
            except (ValueError, KeyError, OSError):
                pass

        raw = []
        for rel, p in regions:
            d = p.read_bytes()
            for off, nm, cls, rid, ln in records(d):
                if ln:
                    raw.append([nm, rel, off, ln, cls, rid])
        self._adopt(raw)

        if cache:
            try:
                cpath.write_text(json.dumps(
                    {"version": CACHE_VERSION, "stamp": stamp, "entries": raw}),
                    encoding="utf-8")
            except OSError:
                pass

    def _adopt(self, raw):
        for nm, rel, off, ln, cls, rid in raw:
            e = Entry(nm, rel, off, ln, cls, rid)
            self.entries.append(e)
            self.by_name.setdefault(nm.upper(), []).append(e)
            if rid != RID_DONTCARE:
                # Ids are per-load-slot, not unique across the disc: the seven
                # language regions all carry 488/489. First one wins; callers
                # that care use by_name.
                self.by_rid.setdefault(rid, e)

    # -- reading ----------------------------------------------------------

    def _region(self, rel: str) -> bytes:
        d = self._blobs.get(rel)
        if d is None:
            d = (self.backups.get(rel) or (self.root / rel)).read_bytes()
            self._blobs[rel] = d
        return d

    def read(self, entry: Entry) -> bytes:
        """Inflated payload of one record."""
        key = (entry.region, entry.offset)
        d = self._cooked.get(key)
        if d is None:
            blob = self._region(entry.region)
            raw = blob[entry.offset + 0x14: entry.offset + 0x10 + entry.length]
            d = undef(raw)
            self._cooked[key] = d
        return d

    def find(self, name: str, region: str | None = None) -> Entry | None:
        lst = self.by_name.get(name.upper())
        if not lst:
            return None
        if region is None:
            return lst[0]
        for e in lst:
            if e.region == region or e.region.upper().endswith(region.upper()):
                return e
        return None

    def find_all(self, name: str) -> list[Entry]:
        """**Every** copy of a record, which is usually more than one.

        527 of the disc's 4,155 record names appear in two or more regions --
        an aircraft's `.ANM` and `.MPD` are duplicated into `MAIN/SYS/OTHR02.bin`
        alongside the copies in `MAIN/SYS/WEAPON/FIG02.bin`, and the hangar
        models get a second, smaller-textured set under `FH02256.bin`. Which one
        the engine reaches for depends on what it is loading at the time, so
        anything that *replaces* a record has to replace all of them; `find`
        returning the first is only good enough for reading.
        """
        return list(self.by_name.get(name.upper(), ()))

    def get(self, name: str, region: str | None = None) -> bytes:
        e = self.find(name, region)
        if e is None:
            raise KeyError(f"no record named {name!r}"
                           + (f" in {region}" if region else ""))
        return self.read(e)

    def get_by_rid(self, rid: int) -> bytes:
        e = self.by_rid.get(rid)
        if e is None:
            raise KeyError(f"no record with resource id {rid}")
        return self.read(e)

    def glob(self, ext: str | None = None, prefix: str | None = None):
        """Every entry, optionally filtered by extension and/or name prefix."""
        ext = ext.upper().lstrip(".") if ext else None
        prefix = prefix.upper() if prefix else None
        seen = set()
        for e in self.entries:
            if ext and e.ext != ext:
                continue
            if prefix and not e.name.upper().startswith(prefix):
                continue
            key = e.name.upper()
            if key in seen:
                continue
            seen.add(key)
            yield e

    def release(self):
        """Drop cached bytes. The index stays."""
        self._blobs.clear()
        self._cooked.clear()

    def __repr__(self):
        return f"<Archive {self.root} {len(self.entries)} records>"
