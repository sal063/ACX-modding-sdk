#!/usr/bin/env python3
"""Every aircraft costs 1 credit.

    python make.py <path-to-your-game-dir>

Writes game/mods/cheap-jets/assets/PL_PARAM.PRM.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[2]))
from acx_fmt import schema                                    # noqa: E402
from acx_rec import record                                    # noqa: E402

game = Path(sys.argv[1] if len(sys.argv) > 1 else "../../../Ace-Combat-X-Recompilation/game")
t = schema.get("PL_PARAM.PRM")

payload = record.find(game, t.record)[0][1].payload()
rows = t.read(payload)

# Price is the u32 at +372. Not +300 -- that one is the mastery target, and
# getting them mixed up gives you a plane you can buy and never master.
for r in rows:
    r["price"] = 1

out = game / "mods" / "cheap-jets" / "assets"
out.mkdir(parents=True, exist_ok=True)
(out / t.record).write_bytes(t.write(payload, rows))
print(f"{len(rows)} rows, all priced at 1 -> {out / t.record}")
