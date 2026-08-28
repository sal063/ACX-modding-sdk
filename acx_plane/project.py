"""An aircraft under construction, and everything it can carry.

A `Project` is the editable state of one mod: which slot it targets, what its
stats and loadout are, which art replaces which level of detail, what animation
it flies with, and -- for a new roster slot -- what has to happen to the tables
around it.

A plain object with no Qt in it: the GUI edits it, the CLI edits it, and
`build.py` turns it into a mod folder, so the selftest drives all three without
a display.

There are two ways to add an aircraft.

`REPLACE` takes over one of the forty rows -- new model, skin, clips, stats,
name and loadout -- but the result is a different aircraft where an old one
was, not a forty-first entry.

`NEW_SLOT` adds one.  The data half is ordinary: PL_PARAM grows, the -1
sentinel in the +368 column moves so `Aircraft_RowForHangarSlot` reaches the
new row, MMES grows and takes the names, and WND_PRM row 11 and WND_ITEM group
10 gain an entry.  The rest is not data: `Menu_BuildAircraftList` walks exactly
forty positions and `Aircraft_ApplyParts` addresses its clamp rows by byte
offset.  Both are handled from Lua rather than by patching the binary (see
`lua.py`), which is why this needs the mod-hosting build.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

from .catalog import (Catalog, CEILING_ROW, FLOOR_ROW, LONG_NAME_BASE,
                      SHORT_NAME_BASE, WEAPON_EMPTY, mmes_grow, mmes_write)
from .paths import ensure_acxmodel

ensure_acxmodel()

from acx_fmt import schema                                    # noqa: E402
from acx_rec import record                                    # noqa: E402
from acxmodel import scene                                    # noqa: E402

REPLACE = "replace"
NEW_SLOT = "new-slot"

#: The hangar aircraft list is a fixed grid, and this is the thing that decides
#: whether a forty-first aircraft is reachable at all.
#:
#: `sub_12D6E4` hands the cursor to `sub_12D474`, which splits it as
#: `row = cursor % 20`, `column = cursor / 20`, moves left and right with
#: `column ^= 1`, and recombines as `20 * column + row`. So there are exactly
#: two columns of twenty. The count at WND_PRM +18 bounds the *draw* and is
#: read by `sub_12D6E4` as the row limit, but the movement never consults it:
#: entry 40 is column 2 row 0, and `column ^= 1` cannot produce a 2.
#:
#: Measured, not assumed -- a probe on Menu_LiveInput through a real hangar
#: session shows window 10 going live with style 4 and the list never exceeding
#: the grid.
HANGAR_COLUMNS = 2
HANGAR_ROWS = 20
HANGAR_MAX = HANGAR_COLUMNS * HANGAR_ROWS

#: The second blocker, and the independent one: `sub_69F34` builds every asset
#: name as `FIG%02d` from the row index, so a row past the shipped forty asks
#: for records that are not on the disc. Giving it art means creating its
#: twelve regions and ~54 records -- `acxreindex.py addregion`, which does not
#: exist yet (adding-aircraft.md M5/M6).
ASSET_ROWS = 41          # FIG00..FIG40 ship; FIG40 is NULLFIG

#: Levels of detail that are the aircraft.  `G` is the landing gear and `F` a
#: one-triangle marker, so a fuselage in either is a second aircraft parked
#: where the wheels go -- scene.AIRFRAME_LODS says the same thing.
AIRFRAME_LODS = tuple(scene.AIRFRAME_LODS)
ALL_LODS = tuple(scene.LOD_SUFFIXES)


class ProjectError(Exception):
    pass


def _field(label: str):
    """The schema field behind a row-dict key.  Imported lazily so `stats` can
    keep importing this module's constants without a cycle."""
    from . import stats
    return stats.field_by_label(label)


@dataclass
class ArtEdit:
    """One imported glTF, and which levels of detail it goes into."""
    path: str = ""
    lods: tuple = AIRFRAME_LODS
    scale: float = 1.0
    fit: bool = False
    skeleton: str = "auto"        # auto | keep | gltf
    animation: str = "auto"       # auto | keep | gltf | retarget
    sockets: str = "auto"         # auto | keep | gltf
    geometry: bool = True
    texture: bool = True


@dataclass
class SkinEdit:
    """One PNG standing in for one .PDW.

    `colour` is the livery index; `None` means every livery the slot has, which
    is what someone importing a single paint scheme almost always wants."""
    path: str = ""
    lods: tuple = AIRFRAME_LODS
    colour: int | None = None


@dataclass
class SocketEdit:
    """A mount point, by name.  Deleting is `delete = True`.

    The name is not decoration: `sub_1F10E4` looks a hardpoint up by it, and
    `WEP12_00` is the rail for whatever sits in row 12 of WPN_PRM.  Rename it
    and the weapon has nowhere to hang."""
    name: str
    bone: str = ""
    position: tuple = (0.0, 0.0, 0.0)
    rotation: tuple = (0.0, 0.0, 0.0)
    lod: str = "P"
    delete: bool = False


class Project:
    def __init__(self, catalog: Catalog, mode: str = REPLACE, fig: int = 0):
        self.catalog = catalog
        self.mode = mode
        self.fig = fig                       # the row being edited / created
        self.name = "my-aircraft"            # the mod folder name
        self.author = ""
        #: row index -> {field label: value}.  More than one row can be edited
        #: in a single mod; they accumulate into one PL_PARAM.PRM.
        self.stat_edits: dict = {}
        #: (base, index) -> text, for MMES.  base is SHORT_NAME_BASE or
        #: LONG_NAME_BASE; languages is which records get it.
        self.names: dict = {}
        self.languages = ("EN",)
        self.art: list = []
        self.skins: list = []
        self.sockets: list = []
        #: The donor row a new slot starts from, so it flies rather than
        #: sitting at zero.
        self.donor = 11
        #: For NEW_SLOT: which aircraft's art the new row is cloned from.
        #: None means "the donor", and that is the right default for a reason
        #: worth stating: FIG40 looks like the obvious choice because it is
        #: unused, but only its `P` set is real. `FIG40H/K/A/G/F` are rooted
        #: `FIG01H`.. -- Typhoon placeholders at roughly half the size -- so an
        #: aircraft cloned from it changes shape and skin every time the camera
        #: switches level of detail, and the framing is computed off a
        #: 75.9-unit P model that then becomes a 42.3-unit H. Its hardpoints
        #: are generic too (`WEP00_*`, `WEP02_*`), so a loadout copied from any
        #: real aircraft has no rails to hang on and the aircraft flies with
        #: guns only. The donor has none of those problems: its LODs agree with
        #: each other and its rails match the loadout you copied.
        self.art_slot = None
        self.emit_lua = True
        self.emit_acxm = False
        #: Filled in by mmes_payloads: (base, fig) -> the MMES row the name
        #: actually went into, which is not base + fig for a relocated slot.
        self.name_rows: dict = {}
        #: The blurb the hangar, the shop and the livery screen show.  A string
        #: with a newline, a list of lines, or a `{lang: lines}` mapping;
        #: None keeps the donor's words.  It cannot simply be written into `MES_450` --
        #: see `acx_plane/description.py` for the three reasons -- so the build
        #: ships a bank of the mod's own and the script redirects the lookup.
        self.description = None
        #: Filled in by the builder: language -> the record name its bank got.
        self.description_banks: dict = {}

    @property
    def art_source(self) -> int:
        """Which aircraft's records a new row is cloned from."""
        return self.donor if self.art_slot is None else self.art_slot

    # -- stats ------------------------------------------------------------

    def row(self, fig: int) -> dict:
        """The row as it will be written: disc values plus this mod's edits."""
        base = dict(self.catalog.aircraft_rows()[fig]) if fig < self.catalog.aircraft_count() \
            else dict(self.catalog.aircraft_rows()[self.donor])
        base.update(self.stat_edits.get(fig, {}))
        return base

    def set_stat(self, fig: int, label: str, value, clamp: bool = False):
        """One field of one row.  Returns the value that was stored.

        The range is checked here rather than at build time. A 392-byte row is
        mostly one-byte fields, and `bar_speed = 999` is the obvious first
        thing anybody tries; failing four steps later with struct's own
        "'B' format requires 0 <= number <= 255" names neither the field nor
        the row. With `clamp` the value is brought inside the field instead and
        the caller can compare what it got back with what it passed."""
        f = _field(label)
        if f is None:
            raise ProjectError(
                f"PL_PARAM.PRM has no field {label!r}; "
                f"acx_fmt/schemas/PL_PARAM.toml is the list")
        lim = f.limits
        if lim is not None:
            try:
                value = float(value) if f.is_float else int(value)
            except (TypeError, ValueError):
                raise ProjectError(
                    f"{label} (+{f.off}, {f.type}) takes a "
                    f"{'number' if f.is_float else 'whole number'}, "
                    f"not {value!r}") from None
            lo, hi = lim
            if not lo <= value <= hi:
                if not clamp:
                    raise ProjectError(
                        f"{label} (+{f.off}, {f.type}) cannot hold {value!r}: "
                        f"the range is {lo} .. {hi}")
                value = lo if value < lo else hi
        self.stat_edits.setdefault(fig, {})[label] = value
        return value

    def clear_stat(self, fig: int, label: str) -> None:
        self.stat_edits.get(fig, {}).pop(label, None)

    def edited_fields(self, fig: int) -> set:
        return set(self.stat_edits.get(fig, {}))

    # -- names ------------------------------------------------------------

    def set_name(self, fig: int, short: str | None = None,
                 long: str | None = None) -> None:
        if short is not None:
            self.names[(SHORT_NAME_BASE, fig)] = short
        if long is not None:
            self.names[(LONG_NAME_BASE, fig)] = long

    def name_of(self, fig: int):
        s = self.names.get((SHORT_NAME_BASE, fig), self.catalog.short_name(fig))
        l = self.names.get((LONG_NAME_BASE, fig), self.catalog.long_name(fig))
        return s, l

    # -- loadout ----------------------------------------------------------

    def set_weapon(self, fig: int, slot: int, row: int | None = None,
                   rounds: int | None = None, air_to_air: int | None = None,
                   air_to_ground: int | None = None,
                   price: int | None = None) -> None:
        if not 0 <= slot < 5:
            raise ProjectError(f"slot {slot}: the engine walks five of them "
                               f"(sub_393C4, sub_1AF98)")
        if row is not None:
            self.set_stat(fig, f"weapon_slot_{slot}", row)
        if rounds is not None:
            self.set_stat(fig, f"rounds_slot_{slot}", rounds)
        if air_to_air is not None:
            self.set_stat(fig, f"air_to_air_slot_{slot}", air_to_air)
        if air_to_ground is not None:
            self.set_stat(fig, f"air_to_ground_slot_{slot}", air_to_ground)
        if price is not None:
            self.set_stat(fig, f"price_slot_{slot}", price)

    def loadout(self, fig: int) -> list:
        r = self.row(fig)
        out = []
        for k in range(5):
            w = r.get(f"weapon_slot_{k}", WEAPON_EMPTY)
            out.append({
                "slot": k,
                "weapon": w,
                "name": self.catalog.weapon_name(w),
                "rounds": r.get(f"rounds_slot_{k}", 0),
                "air_to_air": r.get(f"air_to_air_slot_{k}", 0),
                "air_to_ground": r.get(f"air_to_ground_slot_{k}", 0),
                "price": r.get(f"price_slot_{k}", 0),
            })
        return out

    # -- the PL_PARAM payload this project produces ------------------------

    def pl_param_payload(self) -> bytes:
        """The whole table, edits applied, grown if a slot was added."""
        t = schema.get("PL_PARAM.PRM")
        payload = self.catalog.pl_param
        if self.mode == NEW_SLOT:
            payload = self._grow_for_slot(t, payload)
        rows = t.read(payload)
        for fig, edits in self.stat_edits.items():
            if fig >= len(rows):
                continue
            rows[fig].update(edits)
        return t.write(payload, rows)

    def _grow_for_slot(self, t, payload: bytes) -> bytes:
        """Make room for one more aircraft without disturbing the clamps.

        The layout after this is:

            0..39   the shipped aircraft, untouched
            40      the parts CEILING, untouched, hangar_order 0
            41      the parts FLOOR,   untouched, hangar_order 0
            42      the new aircraft,  hangar_order 41
            43      the sentinel,      hangar_order -1

        Rows 40 and 41 stay exactly where `Aircraft_ApplyParts` addresses them
        by byte offset, so the upgrade system keeps working with no patch.
        What moves is the -1: it used to sit on row 40 and stop the scan there,
        and now it sits past the new row.
        """
        have = t.rows(payload)
        want = max(self.fig, FLOOR_ROW) + 2      # aircraft row, then sentinel
        if want > have:
            payload = t.grow(payload, want - have, copy_from=self.donor)
        rows = t.read(payload)
        # clear every hangar position that is not a real aircraft, so no
        # position is claimed twice and the scan does not stop early
        for i in range(len(rows)):
            if i in (CEILING_ROW, FLOOR_ROW):
                rows[i]["hangar_order"] = 0
        last = max(p for p, _r in self.catalog.hangar_order())
        rows[self.fig]["hangar_order"] = last + 1
        for i in range(self.fig + 1, len(rows)):
            rows[i]["hangar_order"] = -1
            break
        return t.write(payload, rows)

    def hangar_position(self) -> int:
        """The 1-based +368 value the new aircraft will hold."""
        return max(p for p, _r in self.catalog.hangar_order()) + 1

    # -- the MMES payloads -------------------------------------------------

    def mmes_payloads(self) -> dict:
        """{record name: payload} for every language this mod writes names to.

        For one of the shipped forty this writes `base + fig` in place, which
        is the slot the engine reads.  For a row past them it must not:
        `351 + 41` is 392, and the **weapon** names start at 384, so a
        forty-second aircraft's long name would land on `MSSL` and every
        aircraft carrying weapon row 9 would show the aeroplane's name instead.
        `762 + 42` is 804, which is `Host Competition`.

        So the names go in rows appended past the stock 1,243 and the script
        redirects the two lookups there -- `MMES_String` recomputes
        `base + 4 + 32*index` on every draw with no bound check, so a hook that
        shifts the returned pointer is all it takes and nothing live is
        overwritten.
        """
        out = {}
        if not self.names:
            return out
        relocate = self.mode == NEW_SLOT and self.fig >= ASSET_ROWS
        self.name_rows = {}
        for lang in self.languages:
            rec = f"MMES_{lang.upper()}.PRM"
            hits = record.find(self.catalog.game, rec)
            if not hits:
                continue
            data = hits[0][1].payload()
            count = struct.unpack_from("<I", data, 0)[0]
            if relocate:
                data = mmes_grow(data, len(self.names))
                for n, ((base, i), text) in enumerate(sorted(self.names.items())):
                    self.name_rows[(base, i)] = count + n
                    data = mmes_write(data, count + n, text)
            else:
                top = max(b + i for b, i in self.names)
                if top >= count:
                    data = mmes_grow(data, top - count + 1)
                for (base, i), text in self.names.items():
                    self.name_rows[(base, i)] = base + i
                    data = mmes_write(data, base + i, text)
            out[rec] = data
        return out

    # -- the menu tables a new slot needs ----------------------------------

    def menu_payloads(self) -> dict:
        """WND_PRM row 11 and WND_ITEM group 10, grown by one entry.

        `docs/formats/menu-system.md` and `adding-aircraft.md` between them say
        what this is: window 11 is the aircraft list and declares how many
        items it has; WND_ITEM group 10 is the forty identical rows behind it,
        and the loader finds the first row with that key and reads `count` from
        there, so the rows for one key have to stay contiguous.
        """
        if self.mode != NEW_SLOT:
            return {}
        out = {}
        wnd = schema.get("WND_PRM.PRM")
        item = schema.get("WND_ITEM.PRM")
        wp = self._payload_or_none("WND_PRM.PRM")
        ip = self._payload_or_none("WND_ITEM.PRM")
        if wp is None or ip is None:
            return out

        wrows = wnd.read(wp)
        key = _first_key(wnd, wrows, 11, "item_count")
        if key is None:
            return out
        wrows[11][key] = int(wrows[11][key]) + 1
        out["WND_PRM.PRM"] = wnd.write(wp, wrows)

        # Which WND_ITEM group backs the aircraft list is the window's own
        # business -- read it rather than assuming 10, so a mod that has
        # already renumbered the menus still lands on the right rows.
        gid = wrows[11].get("item_group", 10)
        irows = item.read(ip)
        group = _item_group(item, irows, gid)
        if group:
            first, last = group[0], group[-1]
            grown = item.grow(ip, 1)
            rows = item.read(grown)
            # insert a clone of the last row of the group and shuffle the rest
            # down, so the group stays contiguous
            clone = dict(rows[last])
            for i in range(len(rows) - 1, last + 1, -1):
                rows[i] = dict(rows[i - 1])
            rows[last + 1] = clone
            out["WND_ITEM.PRM"] = item.write(grown, rows)
        return out

    def _payload_or_none(self, name: str):
        hits = record.find(self.catalog.game, name)
        return hits[0][1].payload() if hits else None

    # -- summary -----------------------------------------------------------

    def needs(self) -> list:
        """The two things a forty-first slot needs beyond the tables, and how
        this mod supplies them.  Both are measured rather than argued."""
        out = []
        if self.mode != NEW_SLOT:
            return out
        if self.hangar_position() > HANGAR_MAX:
            out.append(
                f"hangar position {self.hangar_position()} is past the "
                f"{HANGAR_COLUMNS}x{HANGAR_ROWS} grid sub_12D474 moves in "
                f"(row = c % {HANGAR_ROWS}, column = c / {HANGAR_ROWS}, "
                f"`column ^= 1`) -- the script replaces that step function so "
                f"the columns keep going")
        if self.fig >= ASSET_ROWS:
            out.append(
                f"row {self.fig} asks for FIG{self.fig:02d}* (sub_69F34) and "
                f"the disc ships FIG00..FIG{ASSET_ROWS - 1:02d} -- the whole "
                f"set is cloned from FIG{self.art_source:02d} into new/, which "
                f"is what that directory is for")
        return out

    def report(self) -> list:
        """What this mod will do, in the order it will do it."""
        out = []
        short, long = self.name_of(self.fig)
        if self.mode == NEW_SLOT:
            out.append(f"new roster slot: row {self.fig}, hangar position "
                       f"{self.hangar_position()}, art from FIG{self.art_source:02d}")
            out.append("PL_PARAM.PRM grown; rows 40 and 41 left where "
                       "Aircraft_ApplyParts addresses them")
            for b in self.needs():
                out.append("  " + b)
        else:
            out.append(f"replacing FIG{self.fig:02d} ({short or 'unnamed'})")
        if self.names:
            out.append(f"{len(self.names)} name(s) in "
                       f"{', '.join(self.languages)}")
        n = sum(len(v) for v in self.stat_edits.values())
        if n:
            out.append(f"{n} stat field(s) across "
                       f"{len(self.stat_edits)} row(s)")
        for a in self.art:
            out.append(f"model {Path(a.path).name} -> "
                       f"{''.join(a.lods)} (skeleton {a.skeleton}, "
                       f"animation {a.animation})")
        for s in self.skins:
            col = "every livery" if s.colour is None else f"livery {s.colour}"
            out.append(f"skin {Path(s.path).name} -> {''.join(s.lods)}, {col}")
        if self.sockets:
            out.append(f"{len(self.sockets)} hardpoint edit(s)")
        return out


def _first_key(table, rows, index, want):
    """A field whose name contains `want`, so a schema rename does not break
    this outright."""
    if not rows or index >= len(rows):
        return None
    for k in rows[index]:
        if want in k:
            return k
    return None


def _item_group(table, rows, key_value):
    """Row indices of one WND_ITEM key group, which must stay contiguous.

    A window names a group in its `item_group` field and the loader finds the
    first row carrying that group, so the rows for one group have to stay
    together and everything after them shifts."""
    if not any(f.label == "group" for f in table.fields):
        return []
    return [i for i, r in enumerate(rows) if r.get("group") == key_value]
