#!/usr/bin/env python3
"""Rename things in the menus.

    python make.py <path-to-your-game-dir>

MMES is 1,243 plain-ASCII strings of 32 bytes, one per menu label, and the
engine recomputes the address of each on every draw -- so this is the one
table where an edit is visible the instant you make it. Press F5, open the
Labels tab, retype a row, and watch the menu change under you.

This script does the same thing in bulk.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[2]))
from acx_fmt import schema                                    # noqa: E402
from acx_rec import record                                    # noqa: E402

RENAMES = {
    # The six hangar bars. PL_PARAM +376..+381 are the values; these are the
    # labels, and MMES 470..475 being exactly these six in order is how the
    # two were tied together in the first place.
    470: "Go Fast",
    471: "Shoot Planes",
    472: "Shoot Ground",
    473: "Turn Good",
    474: "Not Wobble",
    475: "Take A Hit",
    # Window 6, the pre-mission menu.
    # (Find any string with: python ../../acxfmt.py show <game> MMES_EN.PRM)
}

game = Path(sys.argv[1] if len(sys.argv) > 1 else "../../../Ace-Combat-X-Recompilation/game")
t = schema.get("MMES_EN.PRM")

# MMES ships once per language and only one is ever loaded, so patch whichever
# language containers are present rather than guessing which you play in.
out = game / "mods" / "callsigns" / "assets"
out.mkdir(parents=True, exist_ok=True)

names = [t.record] + t.aliases
done = 0
for name in names:
    hits = record.find(game, name)
    if not hits:
        continue
    payload = hits[0][1].payload()
    rows = t.read(payload)
    for i, text in RENAMES.items():
        if len(text) > 31:
            raise SystemExit(f"{text!r} is longer than the 31 characters a "
                             f"32-byte NUL-padded cell holds")
        rows[i]["text"] = text
    (out / name).write_bytes(t.write(payload, rows))
    done += 1
    print(f"{name}: {len(RENAMES)} labels")

print(f"wrote {done} language file(s) to {out}")
