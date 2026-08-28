"""Every table and every name an aircraft editor needs, read once.

The point of this module is that nothing above it should ever have to know
where a name comes from.  The engine spreads them across four records and two
index bases:

    MMES_<lang>.PRM  762 + i    the aircraft short name      (sub_17D8D4)
                     351 + i    the aircraft long name       (sub_1AF98 + 351)
                     384 + w    the weapon name for WPN_PRM row w   (sub_1AF98)
                     470..475   the six hangar bar captions
                     492..551   the sixty upgrade parts
                     552..565   the part effect captions
    PL_PARAM.PRM                the aircraft rows themselves
    WPN_PRM.PRM                 100 weapon rows
    GUN_PRM.PRM                 10 gun rows, indexed by PL_PARAM +314
    TP_PARAM.PRM                60 upgrade parts, 5 slots of 12

`sub_1201C8` resolves a label as `Res_GetById(rid[lang]) + 4 + 32*index` with
no bound check, which is why growing MMES past its 1,243 rows is safe and why
a new aircraft can have real names rather than borrowing someone else's.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

from .paths import ensure_acxmodel

ensure_acxmodel()

from acx_fmt import schema                                    # noqa: E402
from acx_rec import record                                    # noqa: E402

SHORT_NAME_BASE = 762
LONG_NAME_BASE = 351
WEAPON_NAME_BASE = 384
BAR_NAME_BASE = 470
PART_NAME_BASE = 492
PART_EFFECT_BASE = 552

#: Which MMES record each language ships as; `sub_1201C8` picks by index.
LANGUAGES = ("JP", "EN", "IT", "KR", "SP", "FR", "GE")

AIRCRAFT_ROWS = 40          # rows 0..39; 40 is the parts ceiling, 41 the floor
CEILING_ROW = 40
FLOOR_ROW = 41
WEAPON_EMPTY = 0xFF

#: How the parts system partitions PL_PARAM: only rows 24..30 have upgrades
#: (`sub_678A0` returns immediately outside that range), which is why a new
#: aircraft simply has no parts and `fittedPart`/`partOwned` never have to grow.
PARTS_ROWS = range(24, 31)


class CatalogError(Exception):
    pass


@dataclass
class WeaponRow:
    index: int
    name: str
    values: dict

    @property
    def label(self) -> str:
        return f"{self.index:3d}  {self.name}" if self.name else f"{self.index:3d}"


@dataclass
class GunRow:
    index: int
    values: dict

    @property
    def label(self) -> str:
        p = self.values.get("power?")
        return f"{self.index}  (power {p})" if p is not None else str(self.index)


@dataclass
class Catalog:
    """Everything read out of one game tree, cached."""

    game: Path
    lang: str = "EN"
    strings: list = field(default_factory=list)
    pl_param: bytes = b""
    wpn_prm: bytes = b""
    gun_prm: bytes = b""
    tp_param: bytes = b""

    # -- construction -----------------------------------------------------

    @classmethod
    def open(cls, game, lang: str = "EN") -> "Catalog":
        game = Path(game)
        c = cls(game=game, lang=lang.upper())
        c.reload()
        return c

    def reload(self) -> None:
        self.pl_param = self._payload("PL_PARAM.PRM")
        self.wpn_prm = self._payload("WPN_PRM.PRM")
        self.gun_prm = self._payload("GUN_PRM.PRM")
        self.tp_param = self._payload("TP_PARAM.PRM", optional=True)
        self.strings = self._load_strings(self.lang)

    def _payload(self, name: str, optional: bool = False) -> bytes:
        hits = record.find(self.game, name)
        if not hits:
            if optional:
                return b""
            raise CatalogError(f"{name} is not in {self.game}")
        return hits[0][1].payload()

    def _load_strings(self, lang: str) -> list:
        for want in (f"MMES_{lang}.PRM", "MMES_EN.PRM"):
            hits = record.find(self.game, want)
            if hits:
                return mmes_strings(hits[0][1].payload())
        return []

    # -- schemas ----------------------------------------------------------

    @property
    def pl_schema(self):
        return schema.get("PL_PARAM.PRM")

    @property
    def wpn_schema(self):
        return schema.get("WPN_PRM.PRM")

    @property
    def gun_schema(self):
        return schema.get("GUN_PRM.PRM")

    # -- strings ----------------------------------------------------------

    def string(self, index: int) -> str:
        if 0 <= index < len(self.strings):
            return self.strings[index]
        return ""

    def short_name(self, fig: int) -> str:
        return self.string(SHORT_NAME_BASE + fig)

    def long_name(self, fig: int) -> str:
        return self.string(LONG_NAME_BASE + fig)

    def weapon_name(self, row: int) -> str:
        if row == WEAPON_EMPTY:
            return "(empty)"
        return self.string(WEAPON_NAME_BASE + row) or f"weapon {row}"

    def bar_names(self) -> list:
        out = [self.string(BAR_NAME_BASE + i) for i in range(6)]
        fallback = ["Speed", "Air-to-Air", "Air-to-Ground", "Mobility",
                    "Stability", "Defense"]
        return [a or b for a, b in zip(out, fallback)]

    def part_name(self, i: int) -> str:
        return self.string(PART_NAME_BASE + i)

    # -- rows -------------------------------------------------------------

    def aircraft_rows(self) -> list:
        t = self.pl_schema
        return [t.read_row(self.pl_param, i)
                for i in range(t.rows(self.pl_param))]

    def aircraft_count(self) -> int:
        return self.pl_schema.rows(self.pl_param)

    def raw_row(self, i: int) -> bytes:
        t = self.pl_schema
        base = t.row_base(i)
        return self.pl_param[base:base + t.stride]

    def weapons(self) -> list:
        t = self.wpn_schema
        out = []
        for i in range(t.rows(self.wpn_prm)):
            out.append(WeaponRow(i, self.weapon_name(i),
                                 t.read_row(self.wpn_prm, i)))
        return out

    def guns(self) -> list:
        t = self.gun_schema
        return [GunRow(i, t.read_row(self.gun_prm, i))
                for i in range(t.rows(self.gun_prm))]

    # -- the roster, the way sub_1C4E8 walks it ---------------------------

    def hangar_order(self) -> list:
        """(position, row) pairs in hangar order.

        `sub_1C4E8` scans the +368 column for the position it wants and stops
        at the first row holding -1, so that sentinel -- not the count word --
        is what actually terminates the roster.  Reproduced here because a new
        slot has to move it and the tool should show what the engine will see.
        """
        t = self.pl_schema
        out = []
        for i in range(t.rows(self.pl_param)):
            pos = t.read_row(self.pl_param, i).get("hangar_order", 0)
            if pos == -1:
                break
            if pos > 0:
                out.append((pos, i))
        out.sort()
        return out

    def sentinel_row(self) -> int:
        """The first row whose hangar_order is -1, i.e. where the scan stops."""
        t = self.pl_schema
        for i in range(t.rows(self.pl_param)):
            if t.read_row(self.pl_param, i).get("hangar_order", 0) == -1:
                return i
        return t.rows(self.pl_param)

    # -- parts ------------------------------------------------------------

    def parts_for(self, fig: int) -> list:
        """The twelve parts of each of the five slots, when this row has any.

        `sub_678A0` returns immediately unless 24 <= aircraft < 31, so for
        every other aircraft the answer is "none" rather than a list
        that will not apply."""
        if fig not in PARTS_ROWS:
            return []
        return [[(12 * s + p, self.part_name(12 * s + p)) for p in range(12)]
                for s in range(5)]


def mmes_strings(data: bytes) -> list:
    """1,243 NUL-padded 32-byte strings after a u32 count (sub_1201C8)."""
    if len(data) < 4:
        return []
    count = struct.unpack_from("<I", data, 0)[0]
    out = []
    for i in range(count):
        o = 4 + 32 * i
        if o + 32 > len(data):
            break
        out.append(data[o:o + 32].split(b"\0")[0].decode("latin-1"))
    return out


def mmes_write(data: bytes, index: int, text: str) -> bytes:
    """One label, NUL-padded to the full 32-byte cell.

    A short write leaves the tail of the old string on screen, because the
    engine reads a fixed-size cell rather than a C string of its own."""
    buf = bytearray(data)
    o = 4 + 32 * index
    if o + 32 > len(buf):
        raise CatalogError(f"MMES has no row {index}")
    raw = text.encode("latin-1", "replace")[:31]
    buf[o:o + 32] = raw + b"\0" * (32 - len(raw))
    return bytes(buf)


def mmes_grow(data: bytes, extra: int) -> bytes:
    """Add rows.  Nothing bounds-checks the count, and sub_1201C8 indexes
    without one either, so this is how a new aircraft gets its own names."""
    count = struct.unpack_from("<I", data, 0)[0]
    end = 4 + 32 * count
    tail = data[end:]
    buf = bytearray(data[:end] + b"\0" * (32 * extra) + tail)
    struct.pack_into("<I", buf, 0, count + extra)
    return bytes(buf)
