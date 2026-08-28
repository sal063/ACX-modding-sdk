#!/usr/bin/env python3
"""acxrec.py -- look into the record stream and pull payloads out of it.

    python acxrec.py find    <game> PL_PARAM.PRM
    python acxrec.py extract <game> PL_PARAM.PRM out.prm [--region MAIN.bin]
    python acxrec.py list    <game> --region MAIN.bin

`extract` writes the payload as the engine registers it, which is exactly what
runtime/hle/modloader.c wants to find in mods/<name>/assets/.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acx_rec import record                                     # noqa: E402


def cmd_find(a):
    hits = record.find(a.game, a.record)
    if not hits:
        print(f"no record named {a.record}")
        return 1
    for rel, r in hits:
        print(f"{rel:44s} rid={r.rid:<5d} class=0x{r.cls:02x} "
              f"{len(r.payload()):>9,} B  registered={r.registered_size():>9,}"
              f"{'  zlib' if r.compressed else ''}")
    return 0


def cmd_extract(a):
    hits = record.find(a.game, a.record)
    if a.region:
        hits = [h for h in hits if h[0].upper() == a.region.upper()]
    if not hits:
        print(f"no record named {a.record}"
              + (f" in {a.region}" if a.region else ""))
        return 1
    if len(hits) > 1:
        print(f"{a.record} is in {len(hits)} regions; pick one with --region:")
        for rel, _ in hits:
            print(f"   {rel}")
        return 1
    rel, r = hits[0]
    data = r.payload()
    Path(a.out).write_bytes(data)
    print(f"{rel}:{r.name} -> {a.out}  {len(data):,} bytes "
          f"(engine registers {r.registered_size():,})")
    return 0


def cmd_list(a):
    cdi = Path(a.game) / "cdi"
    for p in record.regions(a.game):
        rel = p.relative_to(cdi).as_posix()
        if a.region and rel.upper() != a.region.upper():
            continue
        recs = record.walk(p.read_bytes(), rel)
        print(f"{rel}  ({len(recs)} records)")
        for r in recs:
            print(f"   {r.name:14s} rid={r.rid:<5d} class=0x{r.cls:02x} "
                  f"{len(r.payload()):>9,} B"
                  f"{'  zlib' if r.compressed else ''}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("find")
    p.add_argument("game")
    p.add_argument("record")
    p.set_defaults(fn=cmd_find)

    p = sub.add_parser("extract")
    p.add_argument("game")
    p.add_argument("record")
    p.add_argument("out")
    p.add_argument("--region")
    p.set_defaults(fn=cmd_extract)

    p = sub.add_parser("list")
    p.add_argument("game")
    p.add_argument("--region")
    p.set_defaults(fn=cmd_list)

    a = ap.parse_args(argv)
    try:
        return a.fn(a) or 0
    except record.RecordError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
