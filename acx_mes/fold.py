"""Substituting a character the font cannot draw for one it can.

`acx_mes` refuses a missing glyph rather than guessing, and that is the right
default for translation work: silently turning an em dash into a hyphen is how
a translation ends up subtly wrong in every language at once.

Authoring an aircraft description is the case where a refusal is not useful.
The Japanese font has 1,358 cells and no ASCII comma, colon or apostrophe, so
English prose written for the hangar cannot be encoded with it at all -- and the
alternative to substituting is showing the donor's blurb instead, which is worse
and less obvious.

So this exists, opt-in, and it **reports every substitution it makes**.  It only
proposes candidates that are mechanically derivable from the character itself --
its full-width or half-width counterpart, or its Unicode compatibility
decomposition -- so it can widen a comma to `，` but will never invent a
different word.  Anything with no derivable candidate the font has is returned
as still-missing, and the caller decides.
"""

from __future__ import annotations

import unicodedata

#: Pairs with no compatibility relation in Unicode but an unambiguous stand-in
#: in these fonts -- typographic punctuation to its ASCII original, and back.
#: Kept short: every entry here is a judgement call, unlike the mechanical
#: candidates below.
_PAIRS = (
    ("‘", "'"), ("’", "'"), ("“", '"'), ("”", '"'),
    ("–", "-"), ("—", "-"), ("―", "-"), ("−", "-"),
    (" ", " "), ("　", " "),
)


def _candidates(ch: str):
    """Every stand-in derivable from `ch`, best first."""
    out = []
    o = ord(ch)

    def add(c):
        if c and c != ch and c not in out:
            out.append(c)

    # ASCII <-> full width, the pair this game's fonts actually use.
    if 0x21 <= o <= 0x7E:
        add(chr(0xFF00 + o - 0x20))
    elif 0xFF01 <= o <= 0xFF5E:
        add(chr(o - 0xFF00 + 0x20))
    if ch == " ":
        add("　")

    # Unicode's own compatibility decomposition, e.g. 'Ⅱ' -> 'II', '™' -> 'TM'.
    k = unicodedata.normalize("NFKC", ch)
    if k != ch:
        add(k)
    d = unicodedata.normalize("NFKD", ch)
    if d != ch:
        add(d)
        add("".join(c for c in d if not unicodedata.combining(c)))

    for a, b in _PAIRS:
        if ch == a:
            add(b)
        elif ch == b:
            add(a)
    return out


def fold_to_font(text: str, font):
    """`(folded, substitutions, still_missing)`.

    `substitutions` is a list of `(from, to)` in the order they were made, once
    each; `still_missing` lists the characters no candidate covered.  A
    multi-character stand-in is allowed -- `Ⅱ` becomes `II` -- but only when
    every character of it is in the font.
    """
    out, subs, missing, seen = [], [], [], set()
    for ch in text:
        if font.has(ch):
            out.append(ch)
            continue
        for cand in _candidates(ch):
            if all(font.has(c) for c in cand):
                out.append(cand)
                if ch not in seen:
                    seen.add(ch)
                    subs.append((ch, cand))
                break
        else:
            out.append(ch)                    # left for the caller to see
            if ch not in seen:
                seen.add(ch)
                missing.append(ch)
    return "".join(out), subs, missing


def describe(subs) -> str:
    """The substitutions as one line, for a report."""
    return ", ".join(f"{a!r}->{b!r}" for a, b in subs)
