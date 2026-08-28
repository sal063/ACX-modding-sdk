#!/usr/bin/env python3
"""Double the thrust on one aircraft, and give it the Fenrir's top speed.

    python make.py <path-to-your-game-dir> [row]

Row 11 by default -- the aircraft you start the game with, so you can feel it
without buying anything.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[2]))
from acx_fmt import schema                                    # noqa: E402
from acx_rec import record                                    # noqa: E402

game = Path(sys.argv[1] if len(sys.argv) > 1 else "../../../Ace-Combat-X-Recompilation/game")
row_i = int(sys.argv[2]) if len(sys.argv) > 2 else 11

t = schema.get("PL_PARAM.PRM")
payload = record.find(game, t.record)[0][1].payload()
rows = t.read(payload)

fenrir = rows[0]          # row 0 is the Fenrir: 97.75 units = 4,223 km/h
r = rows[row_i]
before = (r["thrust"], r["vmax_at_best_alt"] * 43.2)

r["thrust"] *= 2.0
r["vmax_at_best_alt"] = fenrir["vmax_at_best_alt"]
r["vmax_sea_level"] = fenrir["vmax_sea_level"]

out = game / "mods" / "hot-rod" / "assets"
out.mkdir(parents=True, exist_ok=True)
(out / t.record).write_bytes(t.write(payload, rows))
print(f"row {row_i}: thrust {before[0]:.4f} -> {r['thrust']:.4f}, "
      f"top speed {before[1]:.0f} -> {r['vmax_at_best_alt'] * 43.2:.0f} km/h")
print(f"wrote {out / t.record}")
