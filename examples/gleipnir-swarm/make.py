#!/usr/bin/env python3
"""Put a lot of Gleipnirs in mission 8.

    python make.py <path-to-your-game-dir> [count]

MS00_08 already fields two, so the mission's type table already names the
unit and its model container is already loaded. That makes this an easy mod
and a good first mission edit: no new unit type, no new model, just more
records in a section.
"""
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[2]))
from acx_fmt import schema                                    # noqa: E402
from acx_rec import record                                    # noqa: E402

MISSION = "MS00_08"
CLASS, VARIANT = 1, 9        # -> NPCOBJ class 1 row 118 -> unit 116, GLEIPNIR

game = Path(sys.argv[1] if len(sys.argv) > 1 else "../../../Ace-Combat-X-Recompilation/game")
count = int(sys.argv[2]) if len(sys.argv) > 2 else 20

t = schema.get("OBJ.OMD")
hit = [(rel, r) for rel, r in record.find(game, "OBJ.OMD")
       if MISSION in rel.upper()]
if not hit:
    raise SystemExit(f"{MISSION}: no OBJ.OMD found in {game}")
rel, r = hit[0]
payload = r.payload()

rows = t.read_section(payload, 0)
seed = next((i for i, x in enumerate(rows)
             if x["class"] == CLASS and x["variant"] == VARIANT), None)
if seed is None:
    raise SystemExit(f"{MISSION} has no (class {CLASS}, variant {VARIANT}) "
                     f"placement to copy")
print(f"{rel}: {len(rows)} placements, cloning #{seed}")

# Growing a section rewrites every later section's offset, so it is a separate
# operation from editing values -- see docs/formats.md.
grown = t.grow_section(payload, 0, count, clone=seed)
rows = t.read_section(grown, 0)

base = rows[seed]
for n in range(count):
    p = rows[len(rows) - count + n]
    # A ring around the original, climbing as it goes round. The units are
    # 0.2 m, so 4000 is 800 m.
    ang = 2 * math.pi * n / count
    p["x"] = base["x"] + math.cos(ang) * 4000.0
    p["z"] = base["z"] + math.sin(ang) * 4000.0
    p["y"] = base["y"] + n * 200.0
    p["heading"] = (ang + math.pi) % (2 * math.pi)
    p["route"] = 0xFF                       # no route: they just sit there
    p["side_and_scored"] = 1                # enemy, and not scored -- adding
                                            # scored units would change the
                                            # clear threshold's arithmetic

out = game / "mods" / "gleipnir-swarm" / "assets"
out.mkdir(parents=True, exist_ok=True)
(out / "OBJ.OMD").write_bytes(t.write_section(grown, 0, rows))
print(f"{len(rows)} placements now; wrote {out / 'OBJ.OMD'}")
print("fly MS00_08")
