#!/usr/bin/env python3
"""Build the M1 spike mod: two records, two independent kinds of proof.

WPN_PRM.PRM carries a magic string in slack the game never reads -- 4,412
bytes of payload against `4 + 100*44 = 4,404` used, so the last 8 are free.
sub_BB634 caches `Res_GetByName("WPN_PRM.PRM") + 4` into dword_295A94 at boot,
so if that pointer lands in the mod heap AND the magic is where we put it, the
engine resolved a name to our memory and is reading our bytes.  That check is
automatic and needs nobody to touch a controller.

PL_PARAM.PRM sets every aircraft's price to 1.  That one is for the eyes: the
hangar is the proof, and it exercises the same path a real rebalance mod would.
Price is the u32 at row + 372 (sub_393C4 compares it against the player's
credits and debits the same word) -- not +300, which is the mastery target.
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acx_rec import record                                     # noqa: E402

GAME = Path(sys.argv[1] if len(sys.argv) > 1
            else r"C:\ACX-recomp\Ace-Combat-X-Recompilation\game")
OUT = GAME / "mods" / "spike" / "assets"

PL_STRIDE, PL_PRICE = 392, 372
WPN_STRIDE, WPN_ROWS = 44, 100
MAGIC = b"ACXMOD01"


def one(name):
    hits = record.find(GAME, name)
    if len(hits) != 1:
        raise SystemExit(f"{name}: expected one region, found {len(hits)}")
    return hits[0][1]


def main():
    OUT.mkdir(parents=True, exist_ok=True)

    # ---- PL_PARAM.PRM: every price to 1 -------------------------------
    pl = bytearray(one("PL_PARAM.PRM").payload())
    count = struct.unpack_from("<I", pl, 0)[0]
    if 4 + count * PL_STRIDE > len(pl):
        raise SystemExit(f"PL_PARAM: {count} rows do not fit in {len(pl)} bytes")
    before = [struct.unpack_from("<I", pl, 4 + PL_STRIDE * i + PL_PRICE)[0]
              for i in range(count)]
    for i in range(count):
        struct.pack_into("<I", pl, 4 + PL_STRIDE * i + PL_PRICE, 1)
    (OUT / "PL_PARAM.PRM").write_bytes(pl)
    print(f"PL_PARAM.PRM  {count} rows, {len(pl):,} bytes")
    print(f"   prices were {before[:6]} ... {before[-3:]}")
    print(f"   prices now  all 1")

    # ---- WPN_PRM.PRM: magic in the trailing slack ----------------------
    wp = bytearray(one("WPN_PRM.PRM").payload())
    used = 4 + WPN_ROWS * WPN_STRIDE
    slack = len(wp) - used
    if slack < len(MAGIC):
        raise SystemExit(f"WPN_PRM: only {slack} bytes of slack, need {len(MAGIC)}")
    wp[used:used + len(MAGIC)] = MAGIC
    (OUT / "WPN_PRM.PRM").write_bytes(wp)
    print(f"WPN_PRM.PRM   {WPN_ROWS} rows, {len(wp):,} bytes, "
          f"{slack} bytes of slack")
    print(f"   magic {MAGIC!r} at payload+{used} "
          f"(= the engine's cached pointer + {used - 4})")
    print(f"\nwrote {OUT}")


if __name__ == "__main__":
    main()
