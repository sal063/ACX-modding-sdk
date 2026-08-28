"""Pulling `.MES` and `.TTL` out of a game tree, one language at a time.

The seven language containers all name their records the same way -- every one
of them holds a `MES_450.MES` and a `MES_ALL.TTL` -- so a record name alone does
not identify a bank and everything here is keyed by language as well.

That collision is not just an inconvenience for the reader, it is the reason
`acx_plane` adds a bank instead of replacing one: `modloader.c` matches a
replacement by name, so dropping a `MES_450.MES` into `assets/` would apply the
same bytes to all seven containers, and glyph cell 74 is a different character
in each font.
"""

from __future__ import annotations

from .mes import Bank
from .ttl import Font, FONT_REGIONS

#: Language order as `Config_Language` reports it (`sub_94A0`: the byte at
#: config+332), which is also the order `MMES_String` indexes its resource ids.
LANG_ORDER = ("JP", "EN", "IT", "KR", "SP", "FR", "GE")


_CACHE = {}


def _records(game, rel):
    """Every record of one container, by upper-case name.

    Cached because `iter_records` walks the whole tree and the callers here ask
    seven times in a row for the same thing."""
    key = (str(game), rel)
    if key not in _CACHE:
        from acx_rec import record
        _CACHE[key] = {r.name.upper(): r
                       for rl, r in record.iter_records(game) if rl == rel}
    return _CACHE[key]


def load_font(game, lang: str) -> Font:
    recs = _records(game, FONT_REGIONS[lang])
    for name, r in recs.items():
        if name.endswith(".TTL"):
            return Font.parse(r.payload(), f"{lang}:{name}")
    raise KeyError(f"{FONT_REGIONS[lang]} has no .TTL")


def load_bank(game, lang: str, record_name: str = "MES_450.MES") -> Bank:
    """One language's copy of a bank, with its own font attached."""
    recs = _records(game, FONT_REGIONS[lang])
    font = None
    for name, r in recs.items():
        if name.endswith(".TTL"):
            font = Font.parse(r.payload(), f"{lang}:{name}")
    rec = recs.get(record_name.upper())
    if rec is None:
        raise KeyError(f"{FONT_REGIONS[lang]} has no {record_name}")
    return Bank.parse(rec.payload(), font, f"{lang}:{record_name}")


def load_banks(game, record_name: str = "MES_450.MES") -> dict:
    """`{lang: Bank}` for every language the tree actually ships."""
    out = {}
    for lang in LANG_ORDER:
        try:
            out[lang] = load_bank(game, lang, record_name)
        except KeyError:
            continue                 # a tree with only some containers is fine
    return out
