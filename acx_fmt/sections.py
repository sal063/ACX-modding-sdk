"""The section-table shape: OMD, and everything built on it.

A second format family, and a different shape from the count-plus-stride
tables in schema.py:

    +0x00  u16      a header marker
    +0x02  u16      a second marker
    +0x04  ...      N pairs of (u16 count, u16 offset)

The offset is in 32-bit WORDS, so the byte offset is `offset * 4`.  N is not
stored anywhere: the first pair's byte offset *is* where the header ends, so
`N = pairs[0].offset - 1`.

The strides are not declared; they fall out.

A section runs from its own byte offset to the next one's, and its stride is
that span divided by its count.  docs/formats/OMD.md makes the point that this
is what makes the model trustworthy: every section's span divides evenly by
its count in all 133 files on the disc, which would not happen if the header
were being read wrongly.

So this reader derives the stride and then checks it against whatever the
schema expected.  A mismatch is an error rather than a warning, because a wrong
stride silently reinterprets every record in the section.

Sections with count 0 share the offset of the section after them and occupy no
bytes; there are many, because the section list is a fixed-length schema and
most missions populate only part of it.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path

from .schema import Field, SchemaError


class Section:
    def __init__(self, d, where):
        self.index = int(d["index"])
        self.name = d.get("name", f"section{self.index}")
        self.note = d.get("note", "")
        self.stride = int(d.get("stride", 0))     # 0 = accept whatever it is
        # Sections that share a record shape say so instead of repeating it:
        # MIS.OMD's four condition sections are one 24-byte record read by two
        # functions, and copying the field list four times is how three of the
        # copies quietly drift.
        self.like = d.get("like")
        self.fields = [Field(f, f"{where} section {self.index}")
                       for f in d.get("field", [])]
        for f in self.fields:
            if self.stride and f.off + f.size > self.stride:
                raise SchemaError(
                    f"{where}: section {self.index} field +{f.off} runs past "
                    f"the {self.stride}-byte record")


class SectionTable:
    kind = "sections"

    def __init__(self, doc, path):
        self.path = path
        self.record = doc["record"]
        self.aliases = list(doc.get("aliases", []))
        self.title = doc.get("title", self.record)
        self.region = doc.get("region", "")
        self.live = doc.get("live", "inplace")
        self.live_note = doc.get("live_note", "")
        self.sections = {}
        for s in doc.get("section", []):
            sec = Section(s, path.name)
            if sec.index in self.sections:
                raise SchemaError(f"{path.name}: section {sec.index} twice")
            self.sections[sec.index] = sec
        for sec in self.sections.values():
            if sec.like is None:
                continue
            src = self.sections.get(int(sec.like))
            if src is None or src.like is not None:
                raise SchemaError(f"{path.name}: section {sec.index} says "
                                  f"like = {sec.like}, which is not a section "
                                  f"with its own fields")
            sec.fields = src.fields
            if not sec.stride:
                sec.stride = src.stride

    # -- the header ---------------------------------------------------

    def header(self, payload: bytes):
        """[(count, byte_offset)] for every section, in order."""
        if len(payload) < 8:
            raise SchemaError(f"{self.record}: too short to hold a header")
        first_off = struct.unpack_from("<H", payload, 6)[0]
        n = first_off - 1
        if n <= 0 or 4 + 4 * n > len(payload):
            raise SchemaError(
                f"{self.record}: first section offset {first_off} words gives "
                f"{n} sections, which does not fit {len(payload)} bytes")
        out = []
        for i in range(n):
            count, off = struct.unpack_from("<HH", payload, 4 + 4 * i)
            out.append((count, off * 4))
        return out

    def spans(self, payload: bytes):
        """[(index, count, start, stride)] with the stride derived.

        A section runs from its own offset to the next one's, so every stride
        but the last falls straight out of the header.  The LAST populated
        section has no next offset, and the payload past it carries the
        record builder's padding -- 4, 8 or 12 bytes in the files on this disc
        -- so `span // count` there would be wrong.  For that one the schema's
        declared stride wins when it fits, and only an undeclared last section
        falls back to dividing."""
        head = self.header(payload)
        last = max((i for i, (c, _o) in enumerate(head) if c), default=-1)
        out = []
        for i, (count, start) in enumerate(head):
            end = head[i + 1][1] if i + 1 < len(head) else len(payload)
            span = end - start
            if count == 0:
                out.append((i, 0, start, 0))
                continue
            if span < 0:
                raise SchemaError(f"{self.record}: section {i} ends before it "
                                  f"starts ({start}..{end})")
            if i == last:
                want = self.sections[i].stride if i in self.sections else 0
                if want and count * want <= span:
                    out.append((i, count, start, want))
                    continue
                if span % count:
                    raise SchemaError(
                        f"{self.record}: last section {i} spans {span} bytes "
                        f"over {count} records and the schema declares no "
                        f"stride for it, so the trailing padding cannot be "
                        f"told from the data")
                out.append((i, count, start, span // count))
                continue
            if span % count:
                raise SchemaError(
                    f"{self.record}: section {i} spans {span} bytes over "
                    f"{count} records, which does not divide evenly -- the "
                    f"header is not being read the way the engine reads it")
            out.append((i, count, start, span // count))
        return out

    # -- records ------------------------------------------------------

    def read_section(self, payload, index):
        sec = self.sections.get(index)
        for i, count, start, stride in self.spans(payload):
            if i != index:
                continue
            if sec and sec.stride and count and stride != sec.stride:
                raise SchemaError(
                    f"{self.record}: section {index} derives a stride of "
                    f"{stride}, the schema expects {sec.stride}")
            rows = []
            for r in range(count):
                base = start + r * stride
                if sec and sec.fields:
                    rows.append({f.label: f.read(payload, base)
                                 for f in sec.fields})
                else:
                    rows.append({"raw": payload[base:base + stride].hex()})
            return rows
        raise SchemaError(f"{self.record}: no section {index}")

    def read(self, payload):
        out = {}
        for i, count, _start, _stride in self.spans(payload):
            if count:
                out[i] = self.read_section(payload, i)
        return out

    def write_section(self, payload: bytes, index, rows) -> bytes:
        """Overwrite described fields of one section, in place.

        Same rule as the fixed-stride tables: start from the original bytes so
        undescribed fields survive.  Record counts cannot change here -- the
        header's offsets would all have to move."""
        sec = self.sections.get(index)
        if not sec or not sec.fields:
            raise SchemaError(f"{self.record}: section {index} has no fields "
                              f"described, so there is nothing to write")
        buf = bytearray(payload)
        for i, count, start, stride in self.spans(payload):
            if i != index:
                continue
            if len(rows) > count:
                raise SchemaError(
                    f"{self.record}: {len(rows)} rows given, section {index} "
                    f"holds {count}. Adding a record moves every later "
                    f"section, which is a rebuild and not an edit.")
            by_label = {f.label: f for f in sec.fields}
            for r, row in enumerate(rows):
                base = start + r * stride
                for k, v in row.items():
                    f = by_label.get(k)
                    if f is None:
                        raise SchemaError(f"{self.record}: section {index} has "
                                          f"no field {k!r}")
                    f.write(buf, base, v)
            return bytes(buf)
        raise SchemaError(f"{self.record}: no section {index}")

    # -- rebuilding ---------------------------------------------------

    def grow_section(self, payload: bytes, index: int, extra: int,
                     clone=None) -> bytes:
        """Add records to one section and rewrite the header around it.

        This is the difference between editing a mission and authoring one.
        Every section after the grown one moves, so the header's whole offset
        list is recomputed -- which is exactly why write_section refuses to do
        it and this is a separate operation.

        Offsets are stored in 32-bit words, so every section has to start on a
        4-byte boundary.  Every stride in the OMD family is a multiple of 4
        (44 and 64 included) and the header is 4 + 4N, so that holds by
        construction; it is asserted anyway rather than assumed.
        """
        if extra <= 0:
            raise SchemaError("grow_section needs a positive count")
        sp = self.spans(payload)
        if not any(i == index for i, _c, _s, _st in sp):
            raise SchemaError(f"{self.record}: no section {index}")

        stride = 0
        for i, _c, _s, st in sp:
            if i == index:
                stride = st
        if not stride:
            sec = self.sections.get(index)
            stride = sec.stride if sec else 0
        if not stride:
            raise SchemaError(
                f"{self.record}: section {index} is empty and the schema "
                f"declares no stride, so the record size is unknown")
        if stride % 4:
            raise SchemaError(f"{self.record}: section {index} has a "
                              f"{stride}-byte stride, which is not a multiple "
                              f"of 4, so offsets cannot address it")

        blobs = []
        for i, count, start, st in sp:
            body = bytearray(payload[start:start + count * st])
            if i == index:
                if clone is not None:
                    if not 0 <= clone < count:
                        raise SchemaError(f"{self.record}: section {index} has "
                                          f"no record {clone} to clone")
                    row = bytes(body[clone * stride:(clone + 1) * stride])
                else:
                    row = bytes(stride)
                body += row * extra
            blobs.append((i, len(body) // stride if i == index
                          else (count if st else 0), bytes(body)))

        head_bytes = 4 + 4 * len(sp)
        out = bytearray(payload[:4])
        off = head_bytes
        pairs = []
        for _i, count, body in blobs:
            pairs.append((count, off // 4))
            off += len(body)
        for count, words in pairs:
            out += struct.pack("<HH", count, words)
        for _i, _c, body in blobs:
            out += body
        return bytes(out)

    # -- json and checking --------------------------------------------

    def to_json(self, payload, indent=1):
        return json.dumps({
            "record": self.record,
            "sections": {str(k): v for k, v in self.read(payload).items()},
        }, indent=indent)

    def validate(self, payload):
        sp = self.spans(payload)
        used = max((s + c * st) for _i, c, s, st in sp if c) if any(
            c for _i, c, _s, _st in sp) else 0
        described = sum(1 for i, c, _s, _st in sp
                        if c and self.sections.get(i) and self.sections[i].fields)
        return {
            "sections": len(sp),
            "populated": sum(1 for _i, c, _s, _st in sp if c),
            "described": described,
            "records": sum(c for _i, c, _s, _st in sp),
            "bytes": len(payload),
            "used": used,
            "slack": len(payload) - used,
            "strides": [st for _i, c, _s, st in sp if c],
        }
