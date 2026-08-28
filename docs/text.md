# Text

Every line of dialogue, every briefing and every menu string lives in a `.MES`
bank — 623 of them across seven languages, 45801 messages in total.

They are not stored as text. A message is a list of u16 **font cell indices**
into the `.TTL` glyph table in the same container, so a `.MES` read without its
`.TTL` is a list of integers.

```
python acxmes.py fonts <game>
python acxmes.py list  <game> --lang EN
python acxmes.py show  <game> MES_450 --id 4955
python acxmes.py find  <game> "Fenrir" --all
```

## The fonts

One `MES_ALL.TTL` per language, and they are not the same size:

| | cells | ASCII it cannot draw |
|---|---|---|
| JP | 1358 | `" # $ % ' * , : ; < > @ \ ^ \` { \| } ~` |
| KR | 1041 | `" # $ * : ; < > @ \ ^ \` { \| }` |
| FR | 216 | `" # $ * ; < > @ ^ \` { \| } ~` |
| SP | 212 | `" # $ * < > @ \ ^ \` { \| } ~` |
| IT | 208 | `" # $ * @ \ ^ \` { \| } ~` |
| GE | 203 | `" # $ * < > @ \ ^ \` { \| } ~` |
| EN | 198 | `" # $ * ; < > @ \ ^ \` { \| ~` |

The atlas has one cell per glyph and no more, so **a character with no cell
cannot be drawn**. `acx_mes` refuses rather than substituting, because silently
turning an em dash into a hyphen is how a translation ends up subtly wrong
everywhere.

Where a stand-in is derivable from the character itself — an ASCII comma
widened to `，` for Japanese — `acx_mes.fold` will substitute it, opt-in, and
report every substitution it made. It only proposes candidates derived from the
character (its full-width or half-width counterpart, or its Unicode
compatibility decomposition), so it can widen a comma but cannot invent a word.

## Structure

```
+0x00    char[4]     '.MES'
+0x04    u32         version, 1
+0x08    u32         slot count, 8600 in every file
+0x0C    u32[8600]   byte offset of each message, 0 for absent
+0x866C  ...         the entries
```

The slot index **is** the message id, and it is global across the game: each
bank owns a contiguous slice of the same 8600-slot space, which is why
`MES_450` starts at 4850 and the hangar reads an aircraft description at
`4954 + row`.

```
entry:  u16 tag       small; 0, 3, 4, 11, 14, 61, 63, 65, 66 and others
        u16 lines     the line count, exact on all 45801 entries
        u16 zero
        u16 hold      frames the line is held for
        u16 width     display width of the first line
        u16[] ...     glyph cells and control codes
```

`hold` is not derived from the text — two messages of the same length ship with
219 and 187 — so nothing here changes it unless told to.

## Control codes

The drawing loop (`sub_1CC9A4`) switches on `cell - 0xFFF2`, so the codes are a
dense range and **each takes a fixed number of parameter words after it**.

| code | params | what |
|---|---|---|
| `0xFFFF` | 0 | end of message |
| `0xFFFE` | 1 | line break; the parameter is the next line's width |
| `0xFFF4` | 1 | inline icon; the parameter is the icon id |
| `0xFFF2` | 0 | page break: stops the draw and returns a pointer to resume from |
| `0xFFFA` | 3 | colour, as the low byte of each parameter |
| `0xFFF3` | 2 | unused on this disc |
| `0xFFF6` `0xFFF7` `0xFFF8` `0xFFFC` `0xFFFD` | 1 | unused on this disc |
| `0xFFF5` `0xFFF9` `0xFFFB` | 0 | unused on this disc |

Three consequences for anything that writes one:

* **`0xFFFE` is the only line break.** `0xFFF4` puts an icon in the middle of a
  line. The hangar's `OK: / Cancel:` prompt is one line carrying three icons,
  not four lines.
* **`0xFFF2` does not end the message.** The renderer returns null only for
  `0xFFFF`; for `0xFFF2` it hands back a pointer so the caller can draw the next
  page. A reader that stops there loses everything after it.
* **Parameter words are not glyphs.** `MES_401`'s callsigns look like they begin
  with a cell 255 that no European font has. They begin with
  `0xFFFA 00xx 00xx 00FF`, a colour whose blue is 255.

Only the first line carries its width at a fixed offset; every later line's
width is the parameter of the `0xFFFE` that starts it.

## Editing

`show` prints a message the way it is stored, and `set` reads that same notation
back:

```
[4955]  tag 66  hold 180  3 line(s)  (prompt line kept on edit)
    75  [ Typhoon ] Computer-controlled operation of its control surfaces gives it
    59  exceptional agility at both supersonic and subsonic speeds.
    21* OK：\i{B}\i{C} / Cancel：\i{D}
```

`*` marks a line whose stored width covers an icon, so it cannot be recomputed
and is preserved as authored.

| notation | means |
|---|---|
| `\i{N}` | inline icon |
| `\c{RRGGBB}` | colour |
| `\k{CODE}` / `\k{CODE:a,b}` | any other control code |
| `\g{NNNN}` | a cell the font has no character for |
| `\w{NN}` | a width that cannot be recomputed, leading a line with an icon |
| `\\` | a literal backslash |

The last one is not theoretical: six of the seven fonts have no backslash cell,
but French does and 258 shipped lines use it.

With those, printing a line and reading it back reproduces the same segments,
width and glyph cells for all 71744 lines on the disc.

### Line width

**The game does not wrap.** A line wider than its box runs off the screen and
the rest is unreadable, so whoever writes the text chooses the breaks.

| | widest shipped line | most lines in an entry |
|---|---|---|
| radio | 74 | 6 |
| briefing | 79 | 3 |
| aircraft description | 83 | 2 |

One unit per half-width glyph and two per full-width one. That reproduces the
stored value for all 65440 text-only lines in all seven languages, once four
details measured from the data rather than assumed from Unicode are applied:

* Hangul counts as one. Unicode calls it wide; this font draws it half width.
* Ambiguous-width characters go wide in Japanese and Korean only.
* `…`, `Ⅰ`, `Ⅱ`, `«`, `»` and `°` are full width in **every** language, which is
  what makes `F-4E PhantomⅡ` measure 71 rather than 70.
* `™` is half width even in Japanese and Korean, against the rule above.

```
python acxmes.py check <game> --text "A prototype fighter, fast and expensive."
```

reports the width per line per language, and any character a font cannot draw.

## Writing a bank

An entry that was not touched is copied byte for byte rather than re-encoded, so
packing a bank with no edits returns the input unchanged and an edit cannot
disturb the 45800 entries around it. Re-encoding from the decoded form is
byte-exact on all 45801 anyway, which is what makes it safe to preserve a
prompt line while replacing the text above it.

```
python acxmes.py set <game> MES_450 4955 --text "First line.\nSecond line." --out mods/mine
```

`set` warns about the seven-records-one-name problem: every language container
holds a `MES_450.MES`, the loader matches replacements by name, and a glyph cell
means a different character in each font.

## Aircraft descriptions

For the one case that needs a way around that, `describe` builds a bank the mod
owns instead of replacing one:

```
python acxmes.py describe <game> --slot 42 --donor 11 \
       --text "A clean-sheet airframe built for turn rate." --out mods/mine
```

Three things block writing `MES_450` directly:

1. **The id space only works for forty rows.** The hangar draws the blurb at
   `4954 + row`, the shop at `5852 + row` and the livery screen at
   `4913 + row`. `4913 + 42` is 4955, and so is `4954 + 1`. Past forty rows the
   bases overlap and the id no longer says which screen asked.
2. **`MES_450.MES` is not a unique name**, as above.
3. **The id is live.** `4954 + 42` is 4996, a real multiplayer string.

So the mod ships `ACXD_<lang>.MES` per language through `new/`, and the script
redirects both arguments of `Menu_ShowMesString`: the bank comes from
`Config_Language` and the id base from the call site's return address, since all
five sites are in one function and each uses exactly one base. Nothing in
`MES_450` is touched, in any language.

The aircraft workbench does this for you; see [aircraft.md](aircraft.md).

## Notes

252 cells on the disc point past the end of their language's table, always in
the five European fonts. They are preserved as `\g{NNNN}` rather than dropped,
so a decode and an encode stay inverses.
