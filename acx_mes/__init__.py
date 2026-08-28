"""Reading and writing the game's text.

`.MES` holds every line of dialogue, every briefing and every menu string, but
not as text: a message is a list of font cell indices, u16 numbers indexing the
`.TTL` glyph table in the same container.  Decoded without its `.TTL` a message
is a list of integers.

    from acx_mes import Font, Bank
    font = Font.parse(archive.get("MES_ALL.TTL"))
    bank = Bank.parse(archive.get("MES_450.MES"), font)
    print(bank.text(4996))
    bank.set_text(4996, ["A prototype fighter.", "Fast, and expensive."])
    payload = bank.pack()

Three rules the writer follows.

An untouched entry is copied byte for byte rather than re-encoded, so packing a
bank with no edits returns the input unchanged and an edit cannot disturb the
45,800 entries around it.

A message is lines and a line is segments.  `0xFFFE` breaks a line, `0xFFF4`
places an icon mid-line and `0xFFFA` changes the colour, each followed by
parameter words that are not text.  A reader that splits on every code above
`0xFFF0`, as `docs/formats/MES.md` describes, recovers the bytes but miscounts
the lines and reads an icon as a break, so it cannot rewrite a button prompt.

A character with no cell in the font is refused rather than substituted.  The
atlas has one cell per glyph and no more; English has 198.  See `fold.py` for
opt-in substitution where a stand-in is derivable.
"""

from __future__ import annotations

from .mes import Bank, Entry, Line, Seg, MesError     # noqa: F401
from .ttl import Font, TtlError                      # noqa: F401
from .width import text_width                        # noqa: F401

__all__ = ["Bank", "Entry", "Line", "Seg", "MesError", "Font",
           "TtlError", "text_width"]
__version__ = "1.0.0"
