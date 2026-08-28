"""`.MES` -- a bank of messages, indexed by a global id.

`docs/formats/MES.md` is the reference for the container:

    +0x00    char[4]     '.MES'
    +0x04    u32         version, 1
    +0x08    u32         slot count, 8600 in every file
    +0x0C    u32[8600]   byte offset of each message, 0 for "not here"
    +0x866C  ...         the entries

The slot index **is** the message id, and it is global across the game: each
bank owns a contiguous slice of the same 8,600-slot space, which is why
`MES_450` starts at 4850 and the hangar reads an aircraft description at
`4954 + row`.

    entry:  u16 tag       small; 0, 3, 4, 11, 14, 61, 63, 65, 66 ...
            u16 lines     how many lines follow
            u16 zero
            u16 hold      frames the line is held for
            u16 width     display width of the first line
            u16[] ...     glyph cells and control codes

THE CONTROL CODES, FROM THE RENDERER

`MES.md` describes a message as runs of text separated by any code >= 0xFFF0,
which reads the bytes correctly but models them wrongly.  The drawing loop in
`sub_1CC9A4` switches on `cell - 0xFFF2`, and every code takes a fixed number of
parameter words after it:

    0xFFF2  page break     0xFFF9  --                0 parameters
    0xFFF5  --             0xFFFB  --
    0xFFFF  end of message

    0xFFF4  inline icon    0xFFFC  --                1 parameter
    0xFFF6  --             0xFFFD  --
    0xFFF7  --             0xFFFE  line break
    0xFFF8  --

    0xFFF3  --                                       2 parameters
    0xFFFA  colour, as the low byte of each           3 parameters

Three consequences, all of which matter to anything that writes one:

  * **A line break is 0xFFFE and nothing else.**  0xFFF4 is an icon in the
    middle of a line, and 0xFFF2 is a page break -- it stops the draw and hands
    the caller a pointer to resume from, where 0xFFFF hands back null.  A
    reader that ends the message at 0xFFF2 loses everything after it.  The hangar's `OK:[][] / Cancel:[]` prompt is
    one line carrying three icons, which is why the entry declares three lines
    while a run-splitting reader counts six.
  * **`lines` is the line count**, exactly, on all 45,801 shipped entries.  It
    is not a count of runs, and it is not decoration -- it is recomputed here
    when the text changes.
  * **The parameter words are not glyphs.**  `MES_401`'s callsigns look like
    they start with a cell 255 that no European font has; they start with
    `0xFFFA 00xx 00xx 00FF`, a colour whose blue is 255.  Reading those three
    words as text is what made ten banks look undecodable.

The width word before each line is the one thing the renderer never reads --
`sub_1CA004` hands it `entry + 10`, past the header and past the first width --
so it is authored metadata.  It counts half-width glyphs, and for a line with
icons it also covers them, which is why `Line.measurable` exists.

**An untouched entry is copied, not re-encoded.**  Packing a bank with no edits
returns the input unchanged by construction rather than by being correct enough,
so one edit cannot disturb the 45,800 entries around it.  Re-encoding from the
decoded form is nonetheless byte-exact on all 45,801, which is what makes an
edit that preserves a prompt line safe.
"""

from __future__ import annotations

import re
import struct

from .ttl import Font
from .width import text_width

MAGIC = b".MES"
HEADER = 12
SLOTS = 8600
ENTRY_BASE = HEADER + 4 * SLOTS         # 0x866C, the same in every file

END_ENTRY = 0xFFFF
PAGE = 0xFFF2
BREAK = 0xFFFE
ICON = 0xFFF4
COLOR = 0xFFFA
CONTROL_FLOOR = 0xFFF0
BACKSLASH = chr(92)

#: Parameter words each control code consumes, straight off the switch in
#: `sub_1CC9A4`.  0xFFF0 and 0xFFF1 are below the switch's base and appear in no
#: shipped bank; they are rejected rather than guessed at.
CODE_PARAMS = {
    0xFFF2: 0, 0xFFF3: 2, 0xFFF4: 1, 0xFFF5: 0,
    0xFFF6: 1, 0xFFF7: 1, 0xFFF8: 1, 0xFFF9: 0,
    0xFFFA: 3, 0xFFFB: 0, 0xFFFC: 1, 0xFFFD: 1,
    0xFFFE: 1, 0xFFFF: 0,
}
#: Only 0xFFFF ends a message.  0xFFF2 stops the *draw* and returns the
#: pointer so the caller can resume from it -- a page break, not an end;
#: `sub_1CC9A4` returns null for 0xFFFF alone, which is how `sub_1CA004`
#: tells 'finished' from 'more to come'.
ENDS = (END_ENTRY,)

#: `\i{N}` an icon, `\c{RRGGBB}` a colour, `\k{CODE}` / `\k{CODE:a,b}` any other
#: control code, `\g{NNNN}` a cell the font has no character for, `\w{NN}` a
#: width that cannot be recomputed, and a doubled backslash a literal one.
#:
#: `\w{}` leads a line only when the line carries an icon, because then the
#: stored width covers pixels that are not characters and summing the text
#: would get it wrong.  A line of plain text never has one -- its width is
#: derived, so writing it down would be a second copy to keep in step.
#:
#: That last case is not theoretical.  Six of the seven fonts have no backslash
#: cell, but French does, and 258 shipped lines use it -- `OK :  \ Annuler :`
#: and friends.  None of them happens to be followed by `i{`, so a simpler
#: notation would survive on this disc by luck; doubling makes it total, so any
#: line at all can be printed and read back unchanged.
_ESCAPE = re.compile(
    r"\\(?:([icgkw])\{([0-9A-Fa-f]{1,6})(?::([0-9A-Fa-f,]*))?\}|(\\))")


class MesError(Exception):
    pass


class Seg:
    """One piece of a line: text, an icon, a colour, or another code."""

    __slots__ = ("kind", "text", "code", "params")

    def __init__(self, kind, text="", code=0, params=()):
        self.kind = kind                  # "text" | "icon" | "color" | "code"
        self.text = text
        self.code = code
        self.params = tuple(params)

    def __repr__(self):
        if self.kind == "text":
            return f"<text {self.text!r}>"
        if self.kind == "icon":
            return f"<icon {self.params[0]}>"
        if self.kind == "color":
            return "<color #%02X%02X%02X>" % tuple(p & 0xFF for p in self.params)
        return f"<code {self.code:04X}{list(self.params) or ''}>"


class Line:
    """One line: its stored width and the segments that make it up."""

    __slots__ = ("width", "segs")

    def __init__(self, width: int, segs=None):
        self.width = width
        self.segs = list(segs or [])

    @property
    def text(self) -> str:
        """Just the characters, with icons and colours dropped."""
        return "".join(s.text for s in self.segs if s.kind == "text")

    @property
    def measurable(self) -> bool:
        """True when the stored width is a sum over characters.

        False as soon as the line carries an icon: the icon's pixels are part
        of the stored width and are drawn from a different atlas, so the width
        cannot be recomputed and must be preserved as authored."""
        return all(s.kind == "text" for s in self.segs)

    def source(self) -> str:
        """The line as an editable string, with escapes for everything else."""
        out = [] if self.measurable else ["\\w{%X}" % self.width]
        for s in self.segs:
            if s.kind == "text":
                out.append(s.text.replace(BACKSLASH, BACKSLASH * 2))
            elif s.kind == "icon":
                out.append("\\i{%X}" % s.params[0])
            elif s.kind == "color":
                out.append("\\c{%02X%02X%02X}"
                           % tuple(p & 0xFF for p in s.params))
            elif s.kind == "page":
                out.append(r"\k{FFF2}")
            else:
                p = ",".join("%X" % x for x in s.params)
                out.append(("\\k{%X:%s}" % (s.code, p)) if p
                           else ("\\k{%X}" % s.code))
        return "".join(out)

    def __repr__(self):
        return f"<Line {self.width} {self.source()!r}>"


class Entry:
    __slots__ = ("id", "tag", "declared", "zero", "hold", "lines", "end",
                 "raw", "dirty")

    def __init__(self, mid, tag, zero, hold, lines, end, raw, declared=None):
        self.id = mid
        self.tag = tag
        self.zero = zero
        self.hold = hold
        self.lines = lines
        self.declared = len(lines) if declared is None else declared
        self.end = end            # 0xFFFF, or 0xFFF2 on the few that use it
        self.raw = raw            # the exact bytes, for untouched passthrough
        self.dirty = False

    @property
    def text(self) -> str:
        return "\n".join(l.text for l in self.lines)

    def source(self) -> str:
        return "\n".join(l.source() for l in self.lines)

    def __repr__(self):
        return f"<Entry {self.id} {len(self.lines)} line(s) {self.text!r}>"


class Bank:
    """One `.MES` record."""

    def __init__(self, version, slots, entries, order, tail, font, name=""):
        self.version = version
        self.slots = slots
        self.entries = entries        # id -> Entry
        self.order = order            # ids in the order they sit in the file
        self.tail = tail              # padding after the last entry
        self.font = font
        self.name = name

    # -- reading ----------------------------------------------------------

    @classmethod
    def parse(cls, data: bytes, font: Font, name: str = "") -> "Bank":
        if len(data) < HEADER or data[:4] != MAGIC:
            raise MesError(f"{name or 'blob'}: not a .MES ({data[:4]!r})")
        version, slots = struct.unpack_from("<II", data, 4)
        if HEADER + 4 * slots > len(data):
            raise MesError(f"{name or 'blob'}: {slots} slots need "
                           f"{HEADER + 4 * slots} bytes, the record is "
                           f"{len(data)}")
        offs = struct.unpack_from(f"<{slots}I", data, HEADER)

        live = sorted(((o, i) for i, o in enumerate(offs) if o),
                      key=lambda x: x[0])
        entries, order, end = {}, [], HEADER + 4 * slots
        for off, mid in live:
            if off + 8 > len(data):
                raise MesError(f"{name}: id {mid} points past the record")
            e, stop = _read_entry(data, off, mid, font, name)
            entries[mid] = e
            order.append(mid)
            end = max(end, stop)
        return cls(version, slots, entries, order, data[end:], font, name)

    @classmethod
    def empty(cls, font: Font, name: str = "", slots: int = SLOTS) -> "Bank":
        """A valid, empty bank for a mod to fill.

        Used for the description banks a new aircraft ships: rather than
        replace `MES_450` -- which would clobber whatever live string sits at
        the id being written, and which the loader would apply to all seven
        languages at once since every copy has the same record name -- the mod
        adds a bank of its own and the script points the lookup at it.
        """
        return cls(1, slots, {}, [], b"", font, name)

    def __contains__(self, mid):
        return mid in self.entries

    def __len__(self):
        return len(self.entries)

    def ids(self) -> list:
        return sorted(self.entries)

    def text(self, mid: int):
        e = self.entries.get(mid)
        return e.text if e else None

    def lines(self, mid: int) -> list:
        e = self.entries.get(mid)
        return [l.text for l in e.lines] if e else []

    def source(self, mid: int) -> list:
        """Each line as an editable string, escapes and all."""
        e = self.entries.get(mid)
        return [l.source() for l in e.lines] if e else []

    # -- writing ----------------------------------------------------------

    def prompt_lines(self, mid: int) -> int:
        """How many trailing lines carry something other than text.

        Which is the thing an editor must not touch: a button prompt is a line
        of text plus icons, and the icons are the half a writer cannot retype.
        Over the 280 aircraft descriptions in every language this is 1 for all
        three id bases."""
        e = self.entries.get(mid)
        if not e:
            return 0
        n = 0
        for l in reversed(e.lines):
            if l.measurable:
                break
            n += 1
        return n

    def set_text(self, mid: int, lines, tag: int = None, hold: int = None,
                 lang: str = "EN") -> Entry:
        """Replace one message.  `lines` is a list, or a string with `\\n`.

        A break is typed as `\\n` and not as a real newline for the reason
        `MES.md` gives: a table cell's editor treats Return as "finish
        editing".

        `hold` is left alone by default.  It is how long the line stays on
        screen and it is not the editor's to guess: two messages of the same
        length ship with 219 and 187.
        """
        if isinstance(lines, str):
            lines = lines.split("\n")
        lines = [str(x) for x in lines]

        bad = {}
        for text in lines:
            for ch in self.font.missing(_plain(text)):
                bad[ch] = bad.get(ch, 0) + 1
        if bad:
            raise MesError(
                f"{self.name or 'bank'} id {mid}: the font has no cell for "
                + ", ".join(f"{c!r} (U+{ord(c):04X})" for c in bad)
                + ". The atlas has one cell per glyph and no more, so this "
                  "cannot be drawn; adding it means a new .TTL entry AND the "
                  "artwork in FTGRAPH0.PRM.")

        old = self.entries.get(mid)
        built = [_parse_source(t, lang) for t in lines]
        e = Entry(mid,
                  old.tag if tag is None and old else (tag or 0),
                  old.zero if old else 0,
                  old.hold if hold is None and old else (hold or 0),
                  built,
                  old.end if old else END_ENTRY,
                  b"")
        e.dirty = True
        if mid not in self.entries:
            self.order.append(mid)
        self.entries[mid] = e
        return e

    def set_lines(self, mid: int, lines, keep_tail=None,
                  lang: str = "EN") -> Entry:
        """Replace the leading lines of a message and keep the rest verbatim.

        Which is what the menu entries need.  An aircraft description in
        `MES_450` is three lines --

            (75) '[ Typhoon ] Computer-controlled operation of its control ...'
            (59) 'exceptional agility at both supersonic and subsonic speeds.'
            (21) 'OK:\\i{B}\\i{C} / Cancel:\\i{D}'

        -- and the third is a button prompt whose icons come out of a different
        atlas and whose width covers them.  The default keeps whatever
        `prompt_lines` identifies, so the text is replaced and the prompt
        survives with the width the game stored; pass `keep_tail` to say so
        explicitly.
        """
        if keep_tail is None:
            keep_tail = self.prompt_lines(mid)
        old = self.entries.get(mid)
        tail = []
        if keep_tail and old:
            tail = [Line(l.width, list(l.segs))
                    for l in old.lines[len(old.lines) - keep_tail:]]
        e = self.set_text(mid, lines, lang=lang)
        e.lines.extend(tail)
        e.declared = len(e.lines)      # the header counts the prompt line too
        return e

    def copy_entry(self, src: int, dst: int, src_bank: "Bank" = None) -> Entry:
        """Point one id at another's text, by copying the bytes.

        What a new aircraft's description wants: the donor's words, exactly,
        with nothing re-encoded.  `src_bank` copies out of another bank, which
        is how a mod's own bank is seeded from `MES_450` -- the glyph cells
        stay as they were, so it is only valid between banks of one language.
        """
        book = src_bank or self
        s = book.entries.get(src)
        if s is None:
            raise MesError(f"{book.name or 'bank'}: no message {src} to copy")
        e = Entry(dst, s.tag, s.zero, s.hold,
                  [Line(l.width, list(l.segs)) for l in s.lines],
                  s.end, s.raw)
        if dst not in self.entries:
            self.order.append(dst)
        self.entries[dst] = e
        return e

    def pack(self) -> bytes:
        """Back to a record payload.

        Entries keep the order they had in the file and new ones go on the end,
        so a bank with no edits packs to the bytes it was parsed from."""
        body = bytearray()
        offs = [0] * self.slots
        for mid in self.order:
            e = self.entries.get(mid)
            if e is None:
                continue
            if mid >= self.slots:
                raise MesError(f"{self.name or 'bank'}: id {mid} is past the "
                               f"{self.slots}-slot table")
            offs[mid] = ENTRY_BASE + len(body)
            body += e.raw if (e.raw and not e.dirty) else _write_entry(e, self.font)
        out = bytearray(MAGIC)
        out += struct.pack("<II", self.version, self.slots)
        out += struct.pack(f"<{self.slots}I", *offs)
        out += body
        out += self.tail
        return bytes(out)

    def __repr__(self):
        return f"<Bank {self.name or '?'} {len(self.entries)} message(s)>"


# ---------------------------------------------------------------------------

def _read_entry(data: bytes, off: int, mid: int, font: Font, name: str):
    tag, nlines, zero, hold = struct.unpack_from("<4H", data, off)
    o = off + 8

    def word():
        nonlocal o
        if o + 2 > len(data):
            raise MesError(f"{name}: id {mid} runs off the end of the record")
        v = struct.unpack_from("<H", data, o)[0]
        o += 2
        return v

    lines = []
    chars = []
    width = word()
    segs = []

    def flush():
        if chars:
            segs.append(Seg("text", "".join(chars)))
            del chars[:]

    end = END_ENTRY
    while True:
        c = word()
        if c < CONTROL_FLOOR:
            # A cell the font has no character for keeps its number, so a
            # decode and an encode stay inverses.
            chars.append(font.char(c) if c < len(font) else "\\g{%04X}" % c)
            continue
        if c not in CODE_PARAMS:
            raise MesError(f"{name}: id {mid} has control code {c:04X}, which "
                           f"sub_1CC9A4 does not handle")
        params = [word() for _ in range(CODE_PARAMS[c])]
        if c in ENDS:
            flush()
            lines.append(Line(width, segs))
            end = c
            break
        if c == BREAK:
            flush()
            lines.append(Line(width, segs))
            width, segs = params[0], []
            continue
        flush()
        kind = ("icon" if c == ICON else "color" if c == COLOR else
                "page" if c == PAGE else "code")
        segs.append(Seg(kind, code=c, params=params))

    return (Entry(mid, tag, zero, hold, lines, end, bytes(data[off:o]),
                  declared=nlines), o)


def _write_entry(e: Entry, font: Font) -> bytes:
    out = bytearray(struct.pack("<4H", e.tag, e.declared, e.zero, e.hold))
    # Only the first line carries its width here.  Every later line's width is
    # the parameter of the 0xFFFE that starts it, so writing both would emit it
    # twice -- which is exactly what a run-splitting reader cannot see, because
    # it reads that parameter as a width in its own right.
    for n, line in enumerate(e.lines):
        if n == 0:
            out += struct.pack("<H", line.width)
        for s in line.segs:
            if s.kind == "text":
                for cell in _cells(s.text, font):
                    out += struct.pack("<H", cell)
            else:
                out += struct.pack("<H", s.code)
                for p in s.params:
                    out += struct.pack("<H", p)
        last = n == len(e.lines) - 1
        out += struct.pack("<H", e.end if last else BREAK)
        if not last:
            out += struct.pack("<H", e.lines[n + 1].width)
    return bytes(out)


def _parse_source(src: str, lang: str = "EN") -> Line:
    """One authored line -- text plus `\\i{}` / `\\c{}` / `\\k{}` -- to a Line.

    The width is recomputed from the characters, which is right exactly when
    the line is plain text.  A line carrying an icon states its width with a
    leading `\\w{}` instead, because the icon's pixels are inside that number
    and no sum over the characters can recover them."""
    segs, chars, i = [], [], 0
    given = None

    def flush():
        if chars:
            segs.append(Seg("text", "".join(chars)))
            del chars[:]

    while i < len(src):
        m = _ESCAPE.match(src, i)
        if not m:
            chars.append(src[i])
            i += 1
            continue
        i = m.end()
        if m.group(4):                     # an escaped literal backslash
            chars.append(BACKSLASH)
            continue
        kind, a, b = m.group(1), int(m.group(2), 16), m.group(3)
        if kind == "w":
            given = a
            continue
        if kind == "g":
            chars.append("\\g{%04X}" % a)          # kept for _cells
        elif kind == "i":
            flush()
            segs.append(Seg("icon", code=ICON, params=(a,)))
        elif kind == "c":
            flush()
            segs.append(Seg("color", code=COLOR,
                            params=((a >> 16) & 0xFF, (a >> 8) & 0xFF,
                                    a & 0xFF)))
        else:
            flush()
            ps = tuple(int(x, 16) for x in (b or "").split(",") if x)
            if CODE_PARAMS.get(a) != len(ps):
                raise MesError(f"control code {a:04X} takes "
                               f"{CODE_PARAMS.get(a)} parameters, got {len(ps)}")
            segs.append(Seg("page" if a == PAGE else "code", code=a, params=ps))
    flush()
    return Line(text_width(_plain(src), lang) if given is None else given,
                segs)


def _cells(text: str, font: Font):
    """Text to glyph cells, honouring the `\\g{NNNN}` escape."""
    out, i = [], 0
    while i < len(text):
        m = _ESCAPE.match(text, i)
        if m and m.group(1) == "g":
            out.append(int(m.group(2), 16))
            i = m.end()
            continue
        if m and m.group(4):
            i = m.end()
            idx = font.index(BACKSLASH)
            if idx is None:
                raise MesError("the font has no cell for a backslash; only "
                               "French has one")
            out.append(idx)
            continue
        idx = font.index(text[i])
        if idx is None:
            raise MesError(f"the font has no cell for {text[i]!r} "
                           f"(U+{ord(text[i]):04X})")
        out.append(idx)
        i += 1
    return out


def _plain(text: str) -> str:
    """The characters the font has to draw.

    An icon, a colour and a bare cell contribute nothing: an icon's pixels are
    counted in the stored width but are not characters; see
    `Line.measurable`.  A doubled backslash is one backslash."""
    return _ESCAPE.sub(lambda m: BACKSLASH if m.group(4) else "", text)


#: Kept for callers written against the older run-based reader.
_strip_escapes = _plain
