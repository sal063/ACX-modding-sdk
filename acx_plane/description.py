"""The description text a new aircraft shows in the hangar, the shop and the
livery screen.

WHY THIS IS NOT JUST "WRITE MES_450"

The hangar draws an aircraft's blurb with

    Menu_ShowMesString("mes_450.mes", base + row, flags)

from five call sites in `sub_162CC`, with three different bases: 4954 and 5852
carry a `OK: / Cancel:` prompt, 4913 carries `Display: / Color: SELECT button`.
Three things stand in the way of simply writing row 42's entry.

1.  **The id space only works for 40 rows.**  4913 + 42 is 4955, which is also
    4954 + 1 -- the Typhoon.  A 43rd row makes the livery-screen id of the new
    aircraft collide with the hangar id of a stock one, and no amount of care
    in the writer fixes that, because the collision is in the game's arithmetic.

2.  **`MES_450.MES` is not a unique record name.**  All seven language
    containers hold one, and `modloader.c` matches a replacement by name, so a
    replacement would be applied to every language at once -- and glyph cell 74
    is a different character in each of the seven fonts.

3.  **The id is live.**  4996 is a real multiplayer string; writing over it is
    the same class of mistake as the MMES name collision that made the new
    slot's description read "Waiting for a response from other player(s)".

WHAT THIS DOES INSTEAD

The mod ships its own bank per language -- `ACXD_EN.MES` and friends, added
through `new/` where nothing else claims the name -- holding exactly three
entries, one per base, seeded from the donor so the button prompt survives with
the widths the game stored.  The script then redirects both arguments:
`Config_Language` picks the bank and the call site's return address picks the
base, so the entry is chosen without ever going through `base + row`.

Nothing in `MES_450` is touched, in any language.
"""

from __future__ import annotations

from acx_mes import Bank, MesError
from acx_mes.fold import fold_to_font, describe as describe_folds
from acx_mes.game import load_bank, LANG_ORDER

#: `Menu_ShowMesString` id bases, by the return address of the call that used
#: them.  Guest addresses: the `jal` in `sub_162CC` plus its delay slot.
#: `sub_162CC` is the only function that uses any of the three.
CALL_SITES = {
    0x0881BD1C: 4954,       # hangar
    0x0881BE08: 4954,       # hangar, second draw
    0x0881BDDC: 5852,       # shop
    0x0881BE5C: 4913,       # livery / display
    0x0881BE90: 4913,       # livery / display, second draw
}

#: Where each base's text goes inside the mod's own bank.  Arbitrary -- the
#: bank holds nothing else and the script rewrites the id -- so they are picked
#: to be obviously not the game's.
OUR_IDS = {4954: 8000, 5852: 8001, 4913: 8002}

BANK_NAME = "ACXD_{lang}.MES"

#: What the box holds, measured rather than borrowed: the briefing limit of 79
#: is a different box and would reject text the game itself ships.
from acx_mes.width import TEXT_LINES as _LINES, TEXT_WIDTH as _WIDTH

DESC_WIDTH = _WIDTH["description"]
DESC_LINES = _LINES["description"]


class Description:
    """One aircraft's blurb, built for every language the tree ships."""

    def __init__(self, slot: int, donor_row: int):
        self.slot = slot
        self.donor_row = donor_row
        self.banks = {}          # lang -> packed bytes
        self.authored = []       # languages that got the mod's own words
        self.borrowed = []       # languages left reading the donor's
        self.notes = []
        self.folds = {}          # lang -> [(from, to)] substitutions made

    def __repr__(self):
        return (f"<Description slot {self.slot}: {len(self.authored)} authored, "
                f"{len(self.borrowed)} from the donor>")


def _as_lines(text):
    if text is None:
        return None
    if isinstance(text, str):
        return text.split("\n")
    return [str(x) for x in text]


def build(game, slot: int, donor_row: int, text=None,
          fold: bool = True) -> Description:
    """Build the per-language banks.

    `text` is one language's worth of lines -- a string with `\\n`, or a list --
    used for every language, or a `{lang: lines}` mapping to write them
    separately.

    With `fold`, a character the font has no cell for is replaced by one it
    does have when that is derivable from the character itself -- an ASCII
    comma widened to `，` for Japanese, say -- and every substitution is
    recorded in `folds` and in `notes`.  A language still left with an
    undrawable character keeps the donor's words rather than showing a wrong
    glyph, and says so too.
    """
    d = Description(slot, donor_row)
    by_lang = text if isinstance(text, dict) else {}
    default = None if isinstance(text, dict) else _as_lines(text)

    for lang in LANG_ORDER:
        try:
            src = load_bank(game, lang)
        except KeyError:
            continue
        out = Bank.empty(src.font, BANK_NAME.format(lang=lang))
        want = _as_lines(by_lang.get(lang)) if by_lang else default

        if want and fold:
            folded, subs, missing = [], [], []
            for ln in want:
                f, sb, ms = fold_to_font(ln, src.font)
                folded.append(f)
                subs += [x for x in sb if x not in subs]
                missing += [c for c in ms if c not in missing]
            want = folded
            if subs:
                d.folds[lang] = subs
                d.notes.append(f"{lang}: substituted {describe_folds(subs)}")
            if missing:
                d.notes.append(
                    f"{lang}: no cell for "
                    + ", ".join(f"{c!r} (U+{ord(c):04X})" for c in missing)
                    + " and nothing derivable to stand in, so the donor's "
                      "words are kept")

        wrote = False
        for base, mid in OUR_IDS.items():
            donor_id = base + donor_row
            if donor_id not in src:
                d.notes.append(f"{lang}: MES_450 has no {donor_id}, so base "
                               f"{base} is left to the game")
                continue
            # Seed from the donor: tag, hold and the button prompt, verbatim.
            out.copy_entry(donor_id, mid, src_bank=src)
            if want:
                try:
                    out.set_lines(mid, want, lang=lang)
                    wrote = True
                except MesError as e:
                    d.notes.append(f"{lang}: kept the donor's words -- {e}")
        if out.entries:
            d.banks[lang] = out.pack()
            (d.authored if wrote else d.borrowed).append(lang)
    return d


def check(game, slot: int, donor_row: int, text=None,
          kind: str = "description"):
    """What the text will look like before it is built: width per line.

    The game does not wrap.  A line wider than the box runs off the screen, so
    this reports the measured width against the widest line the shipped
    descriptions use rather than guessing.
    """
    from acx_mes.width import TEXT_WIDTH, text_width
    limit = TEXT_WIDTH.get(kind, DESC_WIDTH)
    rows = []
    lines = _as_lines(text) or []
    for lang in LANG_ORDER:
        try:
            font = load_bank(game, lang).font
        except KeyError:
            continue
        for i, ln in enumerate(lines):
            w = text_width(ln, lang)
            rows.append((lang, i, w, w <= limit, font.missing(ln)))
    return limit, rows
