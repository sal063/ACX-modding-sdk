"""How wide a line is, in the units the game stores.

Every run in a `.MES` is prefixed with its display width, and the unit is a
half-width glyph: one for a half-width character and two for a full-width one.
`docs/formats/MES.md` measures that reading at 99.5% of the 42,035 runs across
all seven languages, and names the two details that had to come from the data
rather than from Unicode:

  * **Hangul counts as one.**  Unicode calls it `W`; this game's font draws it
    half width, and counting it wide scores Korean at 48%.
  * **Ambiguous-width characters go wide in Japanese and Korean only.**  `…` is
    the common one.  Without that, Japanese and Korean sit at about 94%.

The width matters because **the game does not wrap**: a line wider than its box
runs off the screen and the rest is unreadable, so whoever writes the text has
to break the lines.
"""

from __future__ import annotations

import unicodedata

#: Languages whose font draws ambiguous-width characters full width.
WIDE_AMBIGUOUS = frozenset({"JP", "KR"})

#: Characters whose stored width disagrees with Unicode, solved out of the
#: shipped run widths rather than assumed.  Every run is one equation -- its
#: characters' widths sum to the number stored in front of it -- so with ~80,000
#: runs the system is massively over-determined and can simply be propagated
#: from printable ASCII, which the briefing text independently confirms at 1
#: (all 9,202 of its runs recompute exactly).
#:
#: All of these came out of that solve, consistently, in every language that
#: uses them:
#:
#:   …  Ⅰ  Ⅱ    Unicode calls them ambiguous; this font draws them full width
#:              even in English, which is what makes `F-4E PhantomⅡ` measure 71
#:              rather than 70
#:   «  »       full width in French, though Unicode calls them narrow
#:   °          full width in Italian
#:
#: Hangul goes the other way and is handled in `char_width`: Unicode says wide,
#: the solve says 1, and counting it wide scores Korean at 48%.
MEASURED_WIDE = frozenset("…ⅠⅡ«»°")

#: The other direction: Unicode calls these ambiguous, so the rule above would
#: draw them full width in Japanese and Korean, and the shipped widths say
#: otherwise.  `™` is the only one, and it is the whole of the remaining
#: disagreement -- all 58 mismatched lines are a Memory Stick(tm) message.
MEASURED_NARROW = frozenset("™")

#: The widest line the shipped game uses, measured over every mission in
#: English, and the most lines an entry carries.  `docs/formats/MES.md`.
#: `description` is the hangar/shop/livery box, measured over all 840 shipped
#: aircraft descriptions (40 rows x 3 id bases x 7 languages): every one is
#: exactly two lines and the widest is 83, reached by both English and French.
TEXT_WIDTH = {"radio": 74, "briefing": 79, "description": 83}
TEXT_LINES = {"radio": 6, "briefing": 3, "description": 2}

_HANGUL = (
    (0xAC00, 0xD7A3),      # syllables
    (0x1100, 0x11FF),      # jamo
    (0x3130, 0x318F),      # compatibility jamo
)


def _is_hangul(ch: str) -> bool:
    o = ord(ch)
    return any(lo <= o <= hi for lo, hi in _HANGUL)


def char_width(ch: str, lang: str = "EN") -> int:
    """1 for a half-width glyph, 2 for a full-width one."""
    if _is_hangul(ch):
        return 1                      # measured; Unicode would say 2
    if ch in MEASURED_WIDE:
        return 2                      # measured; Unicode calls these narrow
    if ch in MEASURED_NARROW:
        return 1                      # measured; Unicode calls this ambiguous
    ea = unicodedata.east_asian_width(ch)
    if ea in ("W", "F"):
        return 2
    if ea == "A":
        return 2 if lang.upper() in WIDE_AMBIGUOUS else 1
    return 1


def text_width(text: str, lang: str = "EN") -> int:
    return sum(char_width(c, lang) for c in text)


def fits(text: str, lang: str = "EN", kind: str = "radio") -> bool:
    return text_width(text, lang) <= TEXT_WIDTH.get(kind, 74)


def break_lines(text: str, lang: str = "EN", limit: int = None,
                kind: str = "radio") -> list:
    """Split at word boundaries so every line fits.

    A convenience, not a policy: the shipped line breaks are authored, and a
    writer usually wants to choose them.  This is for the case where the text
    came from somewhere else and simply has to be made to fit."""
    limit = limit or TEXT_WIDTH.get(kind, 74)
    out, line = [], ""
    for word in text.split(" "):
        trial = word if not line else line + " " + word
        if text_width(trial, lang) <= limit or not line:
            line = trial
        else:
            out.append(line)
            line = word
    if line:
        out.append(line)
    return out
