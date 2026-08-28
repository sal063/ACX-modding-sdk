"""The few `.PRM` tables the model tools need: aircraft names and the roster.

`.PRM` is not a format, it is an extension (`docs/formats/PRM.md`). Only three
of its 118 shapes matter here:

  * `MMES_<lang>.PRM` -- 1,243 NUL-padded 32-byte ASCII strings after a u32
    count. `sub_1201C8` resolves a label index against the current language's
    copy, whose resource ids are `{JP 94, EN 85, IT 93, KR 95, SP 96, FR 91,
    GE 92}`.
  * `PL_PARAM.PRM` -- 42 rows of 392 bytes; row *i* is `FIG{i:02}`, the mapping
    is the identity (`docs/formats/MPD.md`), and rows 40 and 41 are the parts
    system's ceiling and floor rather than aircraft.
  * `MODEL.PRM` -- 8-byte NUL-padded names, the model manifest.

`sub_17D8D4` computes the short-name string index as `762 + i` directly; the
long name is `351 + i`.
"""

from __future__ import annotations

import struct

MMES_RID = {"JP": 94, "EN": 85, "IT": 93, "KR": 95, "SP": 96, "FR": 91, "GE": 92}
SHORT_NAME_BASE = 762
LONG_NAME_BASE = 351

AIRCRAFT_COUNT = 40          # rows 0..39; 40 and 41 are the clamp rows
PL_PARAM_STRIDE = 392


def mmes_strings(data: bytes) -> list[str]:
    count = struct.unpack_from("<I", data, 0)[0]
    out = []
    for i in range(count):
        o = 4 + 32 * i
        if o + 32 > len(data):
            break
        out.append(data[o:o + 32].split(b"\0")[0].decode("latin-1"))
    return out


def load_names(archive, lang: str = "EN") -> list[str]:
    """`MMES` strings for one language, or [] if that region is not present."""
    try:
        return mmes_strings(archive.get(f"MMES_{lang.upper()}.PRM"))
    except KeyError:
        try:
            return mmes_strings(archive.get_by_rid(MMES_RID[lang.upper()]))
        except (KeyError, ValueError):
            return []


def aircraft_names(archive, lang: str = "EN") -> dict[int, tuple[str, str]]:
    """fig index -> (short name, long name). Empty if the strings are missing."""
    s = load_names(archive, lang)
    out = {}
    for i in range(AIRCRAFT_COUNT + 1):          # FIG40 is NULLFIG, art only
        short = s[SHORT_NAME_BASE + i] if SHORT_NAME_BASE + i < len(s) else ""
        long = s[LONG_NAME_BASE + i] if LONG_NAME_BASE + i < len(s) else ""
        out[i] = (short.strip(), long.strip())
    return out


def pl_param_rows(data: bytes) -> list[bytes]:
    count = struct.unpack_from("<I", data, 0)[0]
    return [data[4 + PL_PARAM_STRIDE * i: 4 + PL_PARAM_STRIDE * (i + 1)]
            for i in range(count)]


def model_names(data: bytes) -> list[str]:
    """`MODEL.PRM`: 8-byte NUL-padded names, no count word."""
    out = []
    for o in range(0, len(data) - 7, 8):
        n = data[o:o + 8].split(b"\0")[0]
        if n:
            out.append(n.decode("latin-1"))
    return out
