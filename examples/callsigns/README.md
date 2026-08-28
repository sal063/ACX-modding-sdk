# callsigns

Renames the six hangar stat bars — Speed, Air-to-Air, Air-to-Ground, Mobility,
Stability, Defense — to something less formal.

```
python make.py ../../../Ace-Combat-X-Recompilation/game
```

Patches all seven language files, so it works whichever one you play in.

## Why this one is instant

`MMES` is 1,243 plain-ASCII strings of 32 bytes. There's no glyph-index
indirection — that's `.MES`, used for subtitles and briefing text, and it's a
much worse time. Menu labels are just text.

`sub_1201C8` computes `Res_GetById(language) + 4 + 32 * index` **every time it
draws a label**, so an edit shows up immediately. Press F5, open the Labels
tab, retype a row and watch the menu change while you look at it. This script
is the bulk version of that.

## Limits

31 characters plus the terminator. The script refuses anything longer rather
than truncating it silently.

Twelve of the 1,243 slots are empty, so there's room for labels of your own if
you're adding menus.

## Finding a string

```
python ../../acxfmt.py show <game> MMES_EN.PRM | grep -i hangar
```

Or just use the Labels tab's filter box, which is faster.

## How 470..475 were identified

They're the six bar labels in order, and `PL_PARAM` +376..+381 are six bytes
in the same order. That correspondence is how the aircraft table's six stat
bytes got named in the first place — one table explaining another.
