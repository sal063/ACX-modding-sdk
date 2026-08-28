"""Describe a format once; read it, write it, diff it and generate from it.

The game has a family of formats with one shape: a u32 count followed by rows
of a fixed stride.  PL_PARAM, WPN_PRM, GUN_PRM and a dozen more in
docs/formats/PRM.md are all that.  Writing a bespoke tool per table is how a
toolkit ends up as eight half-finished scripts, so the table is described in a
TOML file and everything else -- the Python codec, the JSON round trip, the
diff, and the C field tables the in-game editor reads -- is generated from it.

TWO RULES THAT MATTER

Writing starts from the original bytes and overwrites only described fields.
No schema here describes every byte of a row, and the undescribed ones are
real: PL_PARAM has eight bytes of slack past its last row and WPN_PRM has
fifteen untraced bytes per row.  Rebuilding a payload from parsed values alone
would silently drop them.

`traced` is not decoration.  It says a reader was found in the binary, as
opposed to a meaning inferred from which upgrade part modifies the field.  The
editor colours by it, so setting it optimistically turns a guess into a claim.
"""

from __future__ import annotations

import json
import struct
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA_DIR = HERE / "schemas"

# name -> (struct code, size)
TYPES = {
    "f32": ("<f", 4),
    "u8":  ("<B", 1), "s8":  ("<b", 1),
    "u16": ("<H", 2), "s16": ("<h", 2),
    "u32": ("<I", 4), "s32": ("<i", 4),
}

# What each type can hold.  These exist so a caller can ask *before* writing --
# an editor wants to stop the typing, not catch the failure -- and so that when
# a write does fail it can say which field and what the limit is.  `struct`'s
# own message is "'B' format requires 0 <= number <= 255", which is true and
# does not say which of the 133 fields was being written.
LIMITS = {
    "u8":  (0, 255),           "s8":  (-128, 127),
    "u16": (0, 65535),         "s16": (-32768, 32767),
    "u32": (0, 4294967295),    "s32": (-2147483648, 2147483647),
    "f32": (-3.4028235e38, 3.4028235e38),
}


class SchemaError(Exception):
    pass


NUL = b"\x00"


class Field:
    __slots__ = ("off", "type", "name", "note", "traced", "scale", "unit",
                 "len", "count")

    def __init__(self, d, where):
        for k in ("off", "type"):
            if k not in d:
                raise SchemaError(f"{where}: a field is missing '{k}'")
        self.off = int(d["off"])
        self.type = d["type"]
        if self.type != "str" and self.type not in TYPES:
            raise SchemaError(f"{where}: unknown type {self.type!r}")
        self.name = d.get("name", "")
        self.note = d.get("note", "")
        self.traced = bool(d.get("traced", False))
        self.scale = float(d.get("scale", 0.0))
        self.unit = d.get("unit", "")
        self.len = int(d.get("len", 0))
        # A field may repeat: route nodes carry five arguments and a route is
        # up to 32 tokens.  Reads give a list, writes take one.
        self.count = int(d.get("count", 1))
        if self.count < 1:
            raise SchemaError(f"{where}: field +{self.off} has count {self.count}")
        if self.count > 1 and self.type == "str":
            raise SchemaError(f"{where}: a str field cannot repeat")
        if self.type == "str" and self.len <= 0:
            raise SchemaError(f"{where}: a str field needs a 'len'")
        if self.traced and not self.note:
            raise SchemaError(
                f"{where}: field +{self.off} is marked traced with no note. "
                f"'traced' means a reader was found; say which one.")

    @property
    def unit_size(self):
        return self.len if self.type == "str" else TYPES[self.type][1]

    @property
    def size(self):
        return self.unit_size * self.count

    @property
    def label(self):
        return self.name or f"+{self.off}"

    @property
    def limits(self):
        """(low, high) this field can hold, or None for a string."""
        return LIMITS.get(self.type)

    def clamp(self, value):
        """`value` brought inside the field, and whether it had to move.

        An editor wants this rather than an exception: somebody typing 999
        into a hangar bar has said what they meant, and 255 is the closest
        answer -- but they should be told, not silently corrected."""
        lim = self.limits
        if lim is None:
            return value, False
        lo, hi = lim
        if self.type != "f32":
            value = int(value)
        if value < lo:
            return lo, True
        if value > hi:
            return hi, True
        return value, False

    def _pack(self, buf, at, code, value):
        try:
            struct.pack_into(code, buf, at, value)
        except (struct.error, OverflowError) as e:
            lo, hi = self.limits
            raise SchemaError(
                f"{self.label} (+{self.off}, {self.type}) cannot hold "
                f"{value!r}: the range is {lo} .. {hi}") from e

    def read(self, buf, base):
        if self.count > 1:
            n = self.unit_size
            code, _ = TYPES[self.type]
            return [struct.unpack_from(code, buf, base + self.off + i * n)[0]
                    for i in range(self.count)]
        if self.type == "str":
            raw = bytes(buf[base + self.off:base + self.off + self.len])
            return raw.split(NUL)[0].decode("latin-1")
        code, _n = TYPES[self.type]
        return struct.unpack_from(code, buf, base + self.off)[0]

    def write(self, buf, base, value):
        if self.count > 1:
            n = self.unit_size
            code, _ = TYPES[self.type]
            if len(value) != self.count:
                raise SchemaError(f"+{self.off} takes {self.count} values, "
                                  f"got {len(value)}")
            for i, v in enumerate(value):
                self._pack(buf, base + self.off + i * n, code,
                           v if self.type == "f32" else int(v))
            return
        # NUL-padded to the full width: the engine reads a fixed-size
        # cell, so a short write leaves the tail of the old string
        # visible on screen.
        if self.type == "str":
            raw = str(value).encode("latin-1", "replace")[:self.len - 1]
            pad = NUL * (self.len - len(raw))
            buf[base + self.off:base + self.off + self.len] = raw + pad
            return
        code, _n = TYPES[self.type]
        if self.type != "f32":
            try:
                value = int(value)
            except (TypeError, ValueError) as e:
                raise SchemaError(f"{self.label} (+{self.off}, {self.type}) "
                                  f"takes a whole number, not {value!r}") from e
        self._pack(buf, base + self.off, code, value)


class Table:
    kind = "table"

    def __init__(self, doc, path):
        self.path = path
        for k in ("record", "stride"):
            if k not in doc:
                raise SchemaError(f"{path.name}: missing '{k}'")
        self.record = doc["record"]
        # One field list can cover a family: MMES_xx ships once per language
        # and only one is ever loaded, so the editor takes whichever it finds.
        self.aliases = list(doc.get("aliases", []))
        self.title = doc.get("title", self.record)
        self.region = doc.get("region", "")
        self.stride = int(doc["stride"])
        self.header = int(doc.get("header", 4))
        # Most tables put a u32 count at +0 and start records right after.
        # TGT.PMT does not: it has a fixed header with five counts in it, and
        # the one that bounds target indices is a u16 at +4 (sub_914A8 checks
        # against it).  So say where the count is and how wide.
        self.count_at = int(doc.get("count_at", 0))
        self.count_type = doc.get("count_type", "u32")
        if self.count_type not in ("u16", "u32"):
            raise SchemaError(f"{path.name}: count_type must be u16 or u32")
        self.magic = doc.get("magic", "")
        self.float_block = int(doc.get("float_block", 0))
        # A one-field string table reads better as a scrollable list than as
        # a row picker over 1,243 rows.
        self.list_view = bool(doc.get("list_view", False))
        self.live = doc.get("live", "inplace")
        self.live_note = doc.get("live_note", "")
        if self.live not in ("inplace", "copy", "reopen"):
            raise SchemaError(f"{path.name}: live must be 'inplace', 'copy' "
                              f"or 'reopen'")
        self.fields = [Field(f, path.name) for f in doc.get("field", [])]

        seen = {}
        for f in self.fields:
            if f.off in seen:
                raise SchemaError(f"{path.name}: two fields at +{f.off}")
            seen[f.off] = f
            if f.off + f.size > self.stride:
                raise SchemaError(
                    f"{path.name}: field +{f.off} ({f.type}) runs past the "
                    f"{self.stride}-byte row")

    # -- reading ------------------------------------------------------

    def rows(self, payload: bytes) -> int:
        """How many records the payload holds.

        Most tables put the count in a u32 at the front.  A few -- CONT.PRM
        and MODEL.PRM -- have no count word at all, and `header = 0` says so:
        the count is then however many whole records fit, with the record
        builder's padding left over."""
        if len(payload) < self.header:
            raise SchemaError(f"{self.record}: payload is shorter than its header")
        if self.magic and not payload.startswith(self.magic.encode("latin-1")):
            raise SchemaError(f"{self.record}: does not start with "
                              f"{self.magic!r}")
        if self.header == 0:
            return len(payload) // self.stride
        code = "<H" if self.count_type == "u16" else "<I"
        n = struct.unpack_from(code, payload, self.count_at)[0]
        if n * self.stride + self.header > len(payload):
            raise SchemaError(
                f"{self.record}: count says {n} rows of {self.stride}, which "
                f"needs {self.header + n * self.stride} bytes but the payload "
                f"is {len(payload)}")
        return n

    def row_base(self, i):
        return self.header + i * self.stride

    def read_row(self, payload, i):
        base = self.row_base(i)
        return {f.label: f.read(payload, base) for f in self.fields}

    def read(self, payload):
        return [self.read_row(payload, i) for i in range(self.rows(payload))]

    # -- writing ------------------------------------------------------

    def write(self, payload: bytes, rows) -> bytes:
        """Overwrite described fields, leaving every other byte alone.

        Undescribed bytes are not padding -- WPN_PRM has fifteen untraced
        bytes a row and PL_PARAM eight bytes of slack at the end.  Starting
        from the original is what keeps them."""
        buf = bytearray(payload)
        have = self.rows(payload)
        if len(rows) > have:
            raise SchemaError(
                f"{self.record}: {len(rows)} rows given, the payload holds "
                f"{have}. Growing a table is not a byte edit; it needs the "
                f"count word and the space for the rows.")
        by_label = {f.label: f for f in self.fields}
        for i, row in enumerate(rows):
            base = self.row_base(i)
            for k, v in row.items():
                f = by_label.get(k)
                if f is None:
                    raise SchemaError(f"{self.record}: row {i} has no field {k!r}")
                try:
                    f.write(buf, base, v)
                except SchemaError as e:
                    raise SchemaError(f"{self.record} row {i}: {e}") from None
        return bytes(buf)

    def grow(self, payload: bytes, extra: int, copy_from=None) -> bytes:
        """Add rows to the end and bump the count.

        Nothing in the engine bounds-checks these counts, which is what makes
        a new menu window possible at all: WND_PRM ships 200 rows and the
        config object has room for ids up to 255.  New rows are zeroed, or
        cloned from an existing row when `copy_from` is given -- cloning is
        usually right, because a zeroed WND_PRM row is a window with
        no items and no style rather than a blank one."""
        if extra <= 0:
            raise SchemaError("grow needs a positive row count")
        have = self.rows(payload)
        end = self.header + have * self.stride
        tail = payload[end:]                  # the slack every table carries
        row = bytes(self.stride)
        if copy_from is not None:
            if not 0 <= copy_from < have:
                raise SchemaError(f"{self.record}: no row {copy_from} to clone")
            base = self.row_base(copy_from)
            row = payload[base:base + self.stride]
        buf = bytearray(payload[:end] + row * extra + tail)
        struct.pack_into("<I", buf, 0, have + extra)
        return bytes(buf)

    # -- json ---------------------------------------------------------

    def to_json(self, payload, indent=1):
        return json.dumps({
            "record": self.record,
            "stride": self.stride,
            "rows": self.read(payload),
        }, indent=indent)

    def from_json(self, payload, text):
        doc = json.loads(text)
        if doc.get("record") != self.record:
            raise SchemaError(f"that json is for {doc.get('record')!r}, "
                              f"not {self.record!r}")
        return self.write(payload, doc["rows"])

    # -- diff ---------------------------------------------------------

    def diff(self, a: bytes, b: bytes):
        """(row, field, old, new) for every described field that differs."""
        out = []
        n = min(self.rows(a), self.rows(b))
        for i in range(n):
            ba, bb = self.row_base(i), self.row_base(i)
            for f in self.fields:
                va, vb = f.read(a, ba), f.read(b, bb)
                if va != vb:
                    out.append((i, f, va, vb))
        return out

    # -- checking -----------------------------------------------------

    def validate(self, payload):
        """Facts about a real payload, so a wrong stride shows up loudly."""
        n = self.rows(payload)
        used = self.header + n * self.stride
        described = sum(f.size for f in self.fields)
        return {
            "rows": n,
            "bytes": len(payload),
            "used": used,
            "slack": len(payload) - used,
            "described_per_row": described,
            "coverage": described / self.stride if self.stride else 0.0,
            "traced": sum(1 for f in self.fields if f.traced),
            "named": sum(1 for f in self.fields if f.name),
        }


def load_all(directory=None):
    from .sections import SectionTable          # noqa: PLC0415 (cycle)
    directory = Path(directory or SCHEMA_DIR)
    out = {}
    for p in sorted(directory.glob("*.toml")):
        with open(p, "rb") as fp:
            doc = tomllib.load(fp)
        kind = doc.get("kind", "table")
        if kind == "sections":
            t = SectionTable(doc, p)
        elif kind == "table":
            t = Table(doc, p)
        else:
            raise SchemaError(f"{p.name}: unknown kind {kind!r}")
        if t.record in out:
            raise SchemaError(f"two schemas describe {t.record}")
        out[t.record] = t
    return out


def get(record, directory=None):
    tables = load_all(directory)
    key = record.upper()
    for k, v in tables.items():
        if k.upper() == key:
            return v
    raise SchemaError(f"no schema for {record!r}; have "
                      + ", ".join(sorted(tables)))
