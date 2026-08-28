"""The 392-byte PL_PARAM row as something you can edit and reason about.

Every field name, note, unit and scale comes from `acx_fmt/schemas/PL_PARAM.toml`
-- the same description the in-game F5 editor is generated from -- so there is
no second copy to drift.  What this module adds on top is the arithmetic the
engine does with those numbers, reimplemented from the same functions the
schema notes cite, so the editor can show what a change will actually do:

    envelope()      sub_6E3C8 + sub_6E364: max, min and settle speed by altitude
    authority()     sub_6E6AC: how much control you have at a given speed
    sink_rate()     sub_70EA0: how fast you fall below the settle speed
    axis_rates()    the three control axes, in degrees per second at full stick
    clamp_range()   rows 40 and 41, which sub_678A0 clamps parts against

The clamp matters and is easy to get backwards: **row 40 is the ceiling and
row 41 is the floor**, in that order, and it only applies to a field a fitted
part touches, on an aircraft that has parts at all (rows 24..30).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .catalog import CEILING_ROW, FLOOR_ROW, PARTS_ROWS
from .paths import ensure_acxmodel

ensure_acxmodel()

from acx_fmt import schema                                    # noqa: E402

KMH_PER_UNIT = 43.2
METRES_PER_UNIT = 0.2
FPS = 60.0

#: The order the groups are presented in.  Anything a schema names that is not
#: here lands in "Other", so adding a field to the TOML cannot make it vanish.
GROUP_ORDER = (
    "Speed envelope", "Thrust and drag", "Control authority",
    "Pitch", "Yaw", "Roll", "Turn coupling",
    "Gun", "Weapons", "Hangar", "Airframe", "Hit points",
    "Unread", "Padding", "Other",
)

#: Offsets sub_678A0 adds a fitted part's TP_PARAM delta onto, from
#: docs/formats/PRM.md.  Used only to say "a part can move this", never to
#: apply one -- the parts pass is the engine's job.
PART_TOUCHED = (
    {0} | set(range(8, 32, 4)) | set(range(36, 76, 4))
    | set(range(80, 96, 4)) | set(range(104, 140, 4))
    | {288, 296, 304, 308, 377, 378}
)


@dataclass
class FieldView:
    """One schema field, with everything the UI needs to render it."""
    off: int
    type: str
    name: str
    note: str
    traced: bool
    scale: float
    unit: str
    group: str

    @property
    def label(self) -> str:
        return self.name or f"+{self.off}"

    @property
    def is_float(self) -> bool:
        return self.type == "f32"

    @property
    def limits(self):
        """(low, high) this field can hold.

        A 392-byte row is mostly one-byte fields, so "bar_speed can be 255 and
        not 999" is the single most useful thing an editor can know before it
        lets somebody press a key."""
        return schema.LIMITS.get(self.type)

    def clamp(self, value):
        """(value inside the field, whether it had to move)."""
        lim = self.limits
        if lim is None:
            return value, False
        lo, hi = lim
        if not self.is_float:
            value = int(value)
        if value < lo:
            return lo, True
        if value > hi:
            return hi, True
        return value, False

    @property
    def tier(self) -> str:
        """green / amber / grey, the same three tiers the F5 editor uses."""
        if self.traced:
            return "traced"
        return "inferred" if self.name else "unknown"

    def display(self, value) -> str:
        if self.scale:
            return f"{value * self.scale:.6g} {self.unit}"
        return ""


def field_by_label(label: str):
    """One field by the name the row dict uses, or None."""
    for f in fields():
        if f.label == label:
            return f
    return None


def limits_for(label: str):
    """What a named field can hold, for a widget that wants to bound itself
    off the schema rather than off a number typed into the UI."""
    f = field_by_label(label)
    return f.limits if f is not None else None


def fields() -> list:
    """Every PL_PARAM field, in offset order, from the TOML."""
    t = schema.get("PL_PARAM.PRM")
    out = []
    for f in t.fields:
        # `group` is this tool's addition to the schema; a TOML that predates
        # it still loads, it just lands everything in "Other".
        raw = _raw_field(t, f.off)
        out.append(FieldView(f.off, f.type, f.name, f.note, f.traced,
                             f.scale, f.unit, raw.get("group", "Other")))
    out.sort(key=lambda f: f.off)
    return out


def _raw_field(table, off: int) -> dict:
    """The TOML entry for one offset, for keys `Field` does not model."""
    import tomllib
    cache = getattr(_raw_field, "_cache", None)
    if cache is None or cache[0] != table.path:
        with open(table.path, "rb") as fp:
            doc = tomllib.load(fp)
        cache = (table.path, {int(d["off"]): d for d in doc.get("field", [])})
        _raw_field._cache = cache
    return cache[1].get(off, {})


def grouped() -> list:
    """[(group, [FieldView, ...]), ...] in GROUP_ORDER."""
    by = {}
    for f in fields():
        by.setdefault(f.group, []).append(f)
    out = []
    for g in GROUP_ORDER:
        if g in by:
            out.append((g, by.pop(g)))
    for g in sorted(by):
        out.append((g, by[g]))
    return out


# ---------------------------------------------------------------------------
# the engine arithmetic, so an edit can be judged before it is flown
# ---------------------------------------------------------------------------

class Flight:
    """The flight model of one row, as the engine computes it.

    `row` is a dict of the shape `Table.read_row` returns.
    """

    def __init__(self, row: dict):
        self.r = row

    def _g(self, name, default=0.0):
        v = self.r.get(name, default)
        return float(v) if v is not None else default

    # -- speed envelope, sub_6E3C8 and sub_6E364 --------------------------

    def envelope(self, altitude: float):
        """(vmax, vmin, vsettle) in speed units at one altitude, in units.

        sub_6E3C8, verbatim:

            alt <= f0 : vmax = f2 + (alt - f0)*(f2 - f4)/f0
            else      : vmax = f2 + (alt - f0)*(f2 - f3)/(f0 - f1)
            alt <= f7 : vmin = f5 + (f8 - f5)*alt/f7
            else      : vmin = f8 + (alt - f7)*(f8 - f3)/(f7 - f1)

        and the settle speed is sub_6E364's lerp of +24 -> +32 below f7, or f8
        above it.
        """
        f0 = self._g("alt_best_speed")
        f1 = self._g("alt_ceiling")
        f2 = self._g("vmax_at_best_alt")
        f3 = self._g("vmax_at_ceiling")
        f4 = self._g("vmax_sea_level")
        f5 = self._g("vmin_sea_level")
        f6 = self._g("vsettle_sea_level")
        f7 = self._g("alt_speed_ref")
        f8 = self._g("v_at_alt_ref")

        if f0 and altitude <= f0:
            vmax = f2 + (altitude - f0) * (f2 - f4) / f0
        elif (f0 - f1):
            vmax = f2 + (altitude - f0) * (f2 - f3) / (f0 - f1)
        else:
            vmax = f2

        if f7 and altitude <= f7:
            vmin = f5 + (f8 - f5) * altitude / f7
            vset = f6 + (f8 - f6) * altitude / f7
        elif (f7 - f1):
            vmin = f8 + (altitude - f7) * (f8 - f3) / (f7 - f1)
            vset = f8
        else:
            vmin, vset = f8, f8
        return vmax, vmin, vset

    def envelope_kmh(self, altitude_m: float):
        alt = altitude_m / METRES_PER_UNIT
        a, b, c = self.envelope(alt)
        return a * KMH_PER_UNIT, b * KMH_PER_UNIT, c * KMH_PER_UNIT

    def ceiling_m(self) -> float:
        return self._g("alt_ceiling") * METRES_PER_UNIT

    # -- control authority, sub_6E6AC -------------------------------------

    def authority(self, speed: float, altitude: float = 0.0,
                  near_ground: float = 0.0) -> float:
        """object+212 -- the multiplier every stick axis is scaled by."""
        _vmax, vmin, _vset = self.envelope(altitude)
        margin = self._g("authority_margin", 1.0) or 1.0
        ramp = self._g("authority_ramp", 1.0) or 1.0
        bonus = self._g("slow_authority_bonus")
        a204 = _clamp01((speed - (vmin - margin)) / margin)
        a208 = _clamp01((speed - vmin) / ramp)
        vmax, _vmin, _vs = self.envelope(altitude)
        stallness = _clamp01((vmax - speed) / (vmax - vmin)) if vmax > vmin else 0.0
        return (max(stallness, near_ground) * bonus + 1.0) * a208, a204, a208

    # -- sink below the settle speed, sub_70EA0 ---------------------------

    def sink_rate(self, speed: float, altitude: float = 0.0) -> float:
        """World units of altitude lost per frame; 0 above the settle speed."""
        _vmax, vmin, vset = self.envelope(altitude)
        if speed >= vset or vset <= vmin:
            return 0.0
        t = max(0.0, (speed - vmin) / (vset - vmin))
        return (1.0 / FPS) * 100.0 * (1.0 - t)

    # -- the three axes ---------------------------------------------------

    def axis_rates(self, speed: float = None, altitude: float = 0.0):
        """Degrees per second at full stick, per axis.

        A rate field is radians per frame per unit of stick and authority, so
        the readable figure is `rate * authority * 60 * 180/pi`.  With no speed
        given, authority is taken as 1 -- the number the aircraft reaches once
        it is above `authority_ramp` over the stall.
        """
        if speed is None:
            auth = 1.0
        else:
            auth = self.authority(speed, altitude)[0]
        k = auth * FPS * 180.0 / math.pi
        return {
            "pitch": self._g("pitch_rate") * k,
            "yaw": self._g("yaw_rate") * k,
            "roll": self._g("roll_rate") * k,
            "bank turn": self._g("bank_turn_rate") * k,
            "bank climb": self._g("bank_climb_rate") * k,
        }

    def summary(self) -> list:
        """Short human lines, for the panel header."""
        vmax0, vmin0, vset0 = self.envelope_kmh(0.0)
        best = self._g("alt_best_speed") * METRES_PER_UNIT
        vmaxb = self._g("vmax_at_best_alt") * KMH_PER_UNIT
        rates = self.axis_rates()
        return [
            f"top speed   {vmax0:,.0f} km/h at sea level, "
            f"{vmaxb:,.0f} km/h at {best:,.0f} m",
            f"stall       {vmin0:,.0f} km/h    settles at {vset0:,.0f} km/h",
            f"ceiling     {self.ceiling_m():,.0f} m",
            f"roll {rates['roll']:.0f} deg/s   pitch {rates['pitch']:.0f} deg/s"
            f"   yaw {rates['yaw']:.0f} deg/s",
            f"thrust      {self._g('thrust'):.4g}   "
            f"drag {self._g('drag_brake'):.4g}",
        ]


def _clamp01(x: float) -> float:
    return 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)


# ---------------------------------------------------------------------------
# clamps
# ---------------------------------------------------------------------------

def clamp_range(rows: list, field: FieldView):
    """(floor, ceiling) for a field, or None when nothing clamps it.

    sub_678A0 clamps between row 40 (ceiling) and row 41 (floor), in that
    order, and only for the offsets a part can reach.
    """
    if field.off not in PART_TOUCHED:
        return None
    if len(rows) <= FLOOR_ROW:
        return None
    hi = rows[CEILING_ROW].get(field.label)
    lo = rows[FLOOR_ROW].get(field.label)
    if hi is None or lo is None:
        return None
    return (lo, hi)


def has_parts(fig: int) -> bool:
    """Whether sub_678A0 will do anything for this aircraft at all."""
    return fig in PARTS_ROWS


def is_clamp_row(fig: int) -> bool:
    return fig in (CEILING_ROW, FLOOR_ROW)
