"""acxmes -- read and write the game's text.

    acxmes.py list    <game> [--lang EN]
    acxmes.py show    <game> <bank> [--lang EN] [--id N] [--grep TEXT]
    acxmes.py find    <game> <text> [--lang EN] [--all]
    acxmes.py fonts   <game>
    acxmes.py check   <game> --text "..." [--kind briefing]
    acxmes.py set     <game> <bank> <id> --text "..." --out <mod dir> [--lang EN]
    acxmes.py describe <game> --slot 42 --donor 11 --text "..." --out <mod dir>

`show` prints a message the way the format actually stores it: lines, each with
the width the file declares, and `\\i{}` / `\\c{}` / `\\k{}` where the stream
carries an icon, a colour or another control code.  `set` takes that same
notation back, so what is printed can be edited and returned.

ONE THING TO KNOW BEFORE USING `set`

Every language container names its banks identically -- there are seven records
called `MES_450.MES` -- and `modloader.c` matches a replacement by name.  A
replacement therefore lands on all seven at once, and a glyph cell means a
different character in each font, so an English edit shipped this way turns the
other six languages into garbage.  `set` prints which containers it will affect.

`describe` is the way out for the one case that needs it: it builds a bank the
mod owns per language and emits nothing that collides.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from acx_mes import Bank, MesError                            # noqa: E402
from acx_mes.fold import fold_to_font, describe as fold_note  # noqa: E402
from acx_mes.game import LANG_ORDER, load_font                # noqa: E402
from acx_mes.ttl import FONT_REGIONS                          # noqa: E402
from acx_mes.width import TEXT_WIDTH, text_width              # noqa: E402
from acx_rec import record                                    # noqa: E402


def _all_mes(game):
    """Every `.MES` anywhere in the tree, with the language of its container."""
    def lang_of(rel):
        for code, path in FONT_REGIONS.items():
            if rel == path:
                return code
        base = rel.rsplit("/", 1)[-1].upper()
        for code in LANG_ORDER:
            if code in base:
                return code
        return "EN"

    out = []
    for rel, r in record.iter_records(game):
        if r.name.upper().endswith(".MES"):
            out.append((rel, lang_of(rel), r))
    return out


def _open(game, name, lang):
    """One bank by record name, in one language, wherever it lives."""
    name = name.upper()
    if not name.endswith(".MES"):
        name += ".MES"
    font = load_font(game, lang)
    for rel, l, r in _all_mes(game):
        if r.name.upper() == name and l == lang:
            return rel, Bank.parse(r.payload(), font, f"{lang}:{name}")
    raise SystemExit(f"no {name} in the {lang} containers")


# -- commands ---------------------------------------------------------------

def cmd_list(a):
    rows = []
    for rel, lang, r in _all_mes(a.game):
        if a.lang and lang != a.lang:
            continue
        try:
            b = Bank.parse(r.payload(), load_font(a.game, lang), r.name)
        except MesError as e:
            rows.append((r.name, lang, rel, "-", str(e)[:40]))
            continue
        ids = b.ids()
        rows.append((r.name, lang, rel, f"{len(ids)}",
                     f"{ids[0]}..{ids[-1]}" if ids else "empty"))
    rows.sort()
    print(f"{'record':<16} {'lang':<5} {'messages':>9}  {'ids':<14} container")
    for name, lang, rel, n, ids in rows:
        print(f"{name:<16} {lang:<5} {n:>9}  {ids:<14} {rel}")
    print(f"\n{len(rows)} bank(s)")


def cmd_show(a):
    rel, b = _open(a.game, a.bank, a.lang)
    print(f"{b.name}  in {rel}  --  {len(b)} message(s)\n")
    ids = [a.id] if a.id is not None else b.ids()
    shown = 0
    for mid in ids:
        e = b.entries.get(mid)
        if e is None:
            print(f"{mid}: not in this bank")
            continue
        if a.grep and a.grep.lower() not in e.text.lower():
            continue
        shown += 1
        print(f"[{mid}]  tag {e.tag}  hold {e.hold}  {len(e.lines)} line(s)"
              + ("  (prompt line kept on edit)"
                 if b.prompt_lines(mid) else ""))
        for ln in e.lines:
            mark = " " if ln.measurable else "*"
            # The leading width escape is dropped here and nowhere else: the
            # column beside it already says the number, and printing it twice
            # in two bases reads like two different values.
            src = re.sub(r"^\\w\{[0-9A-Fa-f]+\}", "", ln.source())
            print(f"   {ln.width:>4}{mark} {src}")
        if a.limit and shown >= a.limit:
            print(f"\n... stopping at {a.limit}; pass --limit 0 for all")
            break
    print(f"\n{shown} message(s).  * = the width covers an icon and is kept "
          f"as authored.")


def cmd_find(a):
    needle = a.text.lower()
    hits = 0
    for rel, lang, r in _all_mes(a.game):
        if not a.all and lang != a.lang:
            continue
        try:
            b = Bank.parse(r.payload(), load_font(a.game, lang), r.name)
        except MesError:
            continue
        for mid in b.ids():
            e = b.entries[mid]
            # The line that matched, not the first one: an entry is up to four
            # lines and printing line 0 for a hit on line 3 looks like a bug.
            for ln in e.lines:
                if needle in ln.text.lower():
                    hits += 1
                    print(f"{r.name:<15} {lang}  {mid:>5}  {ln.text[:78]}")
                    break
    print(f"\n{hits} match(es)")


def cmd_fonts(a):
    print(f"{'lang':<5} {'cells':>6}  {'duplicates':>10}  container")
    for lang in LANG_ORDER:
        try:
            f = load_font(a.game, lang)
        except KeyError:
            continue
        print(f"{lang:<5} {len(f):>6}  {len(f.duplicates()):>10}  "
              f"{FONT_REGIONS[lang]}")
    print("\nASCII each font cannot draw:")
    for lang in LANG_ORDER:
        try:
            f = load_font(a.game, lang)
        except KeyError:
            continue
        miss = "".join(c for c in map(chr, range(0x20, 0x7F)) if not f.has(c))
        print(f"  {lang}  {miss or '(none)'}")


def cmd_check(a):
    limit = TEXT_WIDTH.get(a.kind, 79)
    lines = a.text.split("\\n")
    print(f"limit {limit} half-width units ({a.kind}); the game does not wrap\n")
    for lang in LANG_ORDER:
        try:
            font = load_font(a.game, lang)
        except KeyError:
            continue
        for i, ln in enumerate(lines):
            folded, subs, missing = fold_to_font(ln, font)
            w = text_width(folded, lang)
            flag = "ok " if w <= limit and not missing else "BAD"
            note = ""
            if subs:
                note += "  folds " + fold_note(subs)
            if missing:
                note += "  NO CELL for " + " ".join(repr(c) for c in missing)
            print(f"{flag} {lang} line {i}  width {w:>3}/{limit}{note}")


def cmd_set(a):
    rel, b = _open(a.game, a.bank, a.lang)
    if a.id not in b:
        raise SystemExit(f"{b.name} has no message {a.id}")
    keep = b.prompt_lines(a.id)
    before = [ln.source() for ln in b.entries[a.id].lines]
    b.set_lines(a.id, a.text.split("\\n"), lang=a.lang)
    after = [ln.source() for ln in b.entries[a.id].lines]

    out = Path(a.out) / "assets"
    out.mkdir(parents=True, exist_ok=True)
    (out / b.name.split(":")[-1]).write_bytes(b.pack())

    print(f"was:")
    for ln in before:
        print("   " + ln)
    print(f"now:")
    for ln in after:
        print("   " + ln)
    print(f"\nwrote {out / b.name.split(':')[-1]}"
          + (f"  ({keep} prompt line(s) kept verbatim)" if keep else ""))

    others = [r for r, l, rec in _all_mes(a.game)
              if rec.name.upper() == b.name.split(":")[-1] and r != rel]
    if others:
        print(f"\n!! {b.name.split(':')[-1]} is also the name of a record in:")
        for r in others:
            print(f"     {r}")
        print("   modloader.c matches a replacement by name, so this file will "
              "be\n   applied to those too -- and a glyph cell is a different "
              "character in\n   each font. Ship this only for a single-language "
              "build, or use\n   'acxmes.py describe' which adds a bank instead "
              "of replacing one.")


def cmd_describe(a):
    from acx_plane import description as desc
    d = desc.build(a.game, a.slot, a.donor, a.text.replace("\\n", "\n"))
    out = Path(a.out) / "new"
    out.mkdir(parents=True, exist_ok=True)
    for lang, payload in d.banks.items():
        name = desc.BANK_NAME.format(lang=lang)
        (out / name).write_bytes(payload)
    print(f"{len(d.banks)} bank(s) written to {out}")
    print(f"  the mod's own words: {' '.join(d.authored) or '(none)'}")
    if d.borrowed:
        print(f"  the donor's words:   {' '.join(d.borrowed)}")
    for n in d.notes:
        print(f"  - {n}")
    print("\nThe script half comes from acxplane.py: a project with "
          "`description` set\nemits the redirect that points the hangar at "
          "these banks.")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="acxmes.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, *, game=True):
        p = sub.add_parser(name)
        if game:
            p.add_argument("game")
        p.set_defaults(fn=fn)
        return p

    p = add("list", cmd_list)
    p.add_argument("--lang", default=None)

    p = add("show", cmd_show)
    p.add_argument("bank")
    p.add_argument("--lang", default="EN")
    p.add_argument("--id", type=int, default=None)
    p.add_argument("--grep", default=None)
    p.add_argument("--limit", type=int, default=40)

    p = add("find", cmd_find)
    p.add_argument("text")
    p.add_argument("--lang", default="EN")
    p.add_argument("--all", action="store_true",
                   help="every language, not just --lang")

    add("fonts", cmd_fonts)

    p = add("check", cmd_check)
    p.add_argument("--text", required=True)
    p.add_argument("--kind", default="description",
                   choices=sorted(TEXT_WIDTH))

    p = add("set", cmd_set)
    p.add_argument("bank")
    p.add_argument("id", type=int)
    p.add_argument("--text", required=True)
    p.add_argument("--lang", default="EN")
    p.add_argument("--out", required=True)

    p = add("describe", cmd_describe)
    p.add_argument("--slot", type=int, required=True)
    p.add_argument("--donor", type=int, required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--out", required=True)

    a = ap.parse_args(argv)
    a.fn(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
