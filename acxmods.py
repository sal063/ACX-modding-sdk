#!/usr/bin/env python3
"""Install `.acxm` mods into an extracted game tree.

    python tools/acxmods.py sync    game        apply whatever is in game/mods
    python tools/acxmods.py list    game
    python tools/acxmods.py info    mymod.acxm
    python tools/acxmods.py remove  game        take them all back out

`sync` is the whole interface. Drop `.acxm` files into `game/mods/`, run it,
play. Delete one and run it again and the original asset comes back. It is what
`play.bat` calls, so in normal use nobody types any of this.

HOW IT STAYS REVERSIBLE
-----------------------
The first time a region is touched, its pristine bytes are copied to
`game/mods/.originals/`. Every `sync` then starts by restoring **every** backed
up region before applying anything, so the result depends only on which `.acxm`
files are present -- not on what was applied last time, or in what order. That
makes add, remove, replace and reorder all the same operation, and it means a
half-finished sync cannot leave a tree that no longer matches any mod set.

Two mods that touch the same record is a conflict, and it is reported rather
than resolved: last-one-wins silently is how people end up with a broken
install they cannot explain.

The archive is re-laid out by `acxreindex.py` afterwards, which rewrites
`_raw/table.bin`, `cdi.manifest` and `disc.manifest` together. That is what
lets a replacement be any size at all.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import acxreindex                                        # noqa: E402
from acxmodel import acxm                                # noqa: E402

STATE = ".acxmods.json"
BACKUP = ".originals"


class Fail(Exception):
    pass


def mods_dir(game: Path) -> Path:
    return Path(game) / "mods"


def _load_mods(md: Path):
    out = []
    for p in sorted(md.glob("*.acxm")):
        try:
            out.append(acxm.read(p))
        except acxm.AcxmError as e:
            print(f"  ! {p.name}: {e}")
    return out


def _backup_path(md: Path, region: str) -> Path:
    return md / BACKUP / region.replace("/", "__")


def _records_of(path: Path, region: str) -> dict:
    """Every record in a region file, by name. Payloads, not region bytes.

    `acxreindex` repacks a region whenever it re-lays out the archive, so two
    files holding exactly the same assets routinely differ byte for byte. Only
    the records are worth comparing.
    """
    chunks, _tail = acxreindex.walk(path.read_bytes(), region)
    return {c.name.upper(): hashlib.sha256(c.payload()).hexdigest()
            for c in chunks}


def _tree_matches(game: Path, md: Path, want: dict) -> bool:
    """Is the tree really in the state the fingerprint says it is?

    The fingerprint alone is not evidence. A sync that was interrupted, a tree
    edited by hand, a `.acxm` deleted while the state file was left behind --
    all of them leave the fingerprint matching and the archive not, and then
    "nothing changed since the last sync" quietly means "your last mod is still
    installed and I will not tell you". So check the assets.
    """
    bdir = md / BACKUP
    if not bdir.is_dir():
        return True
    by_region: dict[str, dict] = {}
    for (region, record), (_name, e) in want.items():
        by_region.setdefault(region, {})[record.upper()] = \
            hashlib.sha256(e.payload).hexdigest()
    for b in sorted(bdir.iterdir()):
        if b.is_dir():
            continue
        region = b.name.replace("__", "/")
        dest = Path(game) / "cdi" / region
        if not dest.is_file():
            return False
        try:
            have = _records_of(dest, region)
            pristine = _records_of(b, region)
        except Exception:                                 # noqa: BLE001
            return False
        wanted = by_region.get(region, {})
        for name, digest in pristine.items():
            expect = wanted.get(name, digest)
            if have.get(name) != expect:
                return False
    return True


def _restore_all(game: Path, md: Path, quiet=False) -> int:
    """Put every backed-up region back. Idempotent."""
    bdir = md / BACKUP
    if not bdir.is_dir():
        return 0
    n = 0
    for b in sorted(bdir.iterdir()):
        if b.is_dir():
            continue
        region = b.name.replace("__", "/")
        dest = Path(game) / "cdi" / region
        if not dest.parent.is_dir():
            continue
        if not dest.is_file() or dest.read_bytes() != b.read_bytes():
            shutil.copyfile(b, dest)
            n += 1
    if n and not quiet:
        print(f"  restored {n} region(s) to stock")
    return n


def cmd_sync(a):
    game = Path(a.game)
    if not (game / "cdi").is_dir():
        raise Fail(f"{game} has no cdi/ -- run tools/cdiextract.py first")
    md = mods_dir(game)
    md.mkdir(parents=True, exist_ok=True)
    (md / BACKUP).mkdir(exist_ok=True)

    mods = _load_mods(md)
    state_path = md / STATE
    want = {}
    for m in mods:
        for e in m.entries:
            key = (e.region, e.record)
            if key in want:
                raise Fail(
                    f"{m.name} and {want[key][0]} both replace {e.record} in "
                    f"{e.region}. Remove one of them; this tool will not pick.")
            want[key] = (m.name, e)

    # Lists, not tuples: this goes through JSON and comes back as lists, and a
    # tuple never compares equal to one. That is why the "nothing changed"
    # short circuit below never fired and every launch rewrote the archive.
    fingerprint = sorted(
        [e.region, e.record, hashlib.sha256(e.payload).hexdigest()[:16]]
        for _n, e in want.values())
    old = {}
    if state_path.is_file():
        try:
            old = json.loads(state_path.read_text("utf-8"))
        except ValueError:
            old = {}
    if not a.force and old.get("fingerprint") == fingerprint \
            and _tree_matches(game, md, want):
        print(f"{len(mods)} mod(s), nothing changed since the last sync")
        return 0

    print(f"{len(mods)} mod(s) in {md}")
    _restore_all(game, md)

    if not want:
        state_path.write_text(json.dumps({"fingerprint": [], "mods": []},
                                         indent=1), encoding="utf-8")
        print("no replacements; tree is stock")
        return _reindex(game, a.quiet)

    # group by region so each one is rewritten once
    by_region: dict[str, list] = {}
    for (region, record), (modname, e) in want.items():
        by_region.setdefault(region, []).append((record, e, modname))

    for region, items in sorted(by_region.items()):
        src = game / "cdi" / region
        if not src.is_file():
            raise Fail(f"{region} is not in this tree "
                       f"(wanted by {items[0][2]})")
        bak = _backup_path(md, region)
        if not bak.is_file():
            bak.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, bak)

        chunks, tail = acxreindex.walk(bak.read_bytes(), region)
        if not chunks:
            raise Fail(f"{region} holds no walkable records")
        index = {c.name.upper(): i for i, c in enumerate(chunks)}
        for record, e, modname in items:
            i = index.get(record.upper())
            if i is None:
                raise Fail(f"{region} has no {record} (wanted by {modname}). "
                           f"It holds: "
                           + ", ".join(c.name for c in chunks[:10])
                           + (" ..." if len(chunks) > 10 else ""))
            old_chunk = chunks[i]
            comp = old_chunk.compressed if e.compress else False
            chunks[i] = acxreindex.Chunk(
                old_chunk.head, acxreindex.build_body(e.payload, comp, 9))
            print(f"  {modname}: {record} "
                  f"{len(old_chunk.payload()):,} -> {len(e.payload):,} bytes")
        src.write_bytes(acxreindex.build_region(chunks, tail))

    state_path.write_text(json.dumps(
        {"fingerprint": fingerprint,
         "mods": [{"name": m.name, "author": m.author,
                   "file": Path(m.path).name,
                   "records": [f"{x.region}:{x.record}" for x in m.entries]}
                  for m in mods]},
        indent=1), encoding="utf-8")
    return _reindex(game, a.quiet)


def _reindex(game: Path, quiet: bool) -> int:
    if quiet:
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = acxreindex.main(["apply", str(game)])
        if rc:
            sys.stdout.write(buf.getvalue())
        return rc
    return acxreindex.main(["apply", str(game)])


def cmd_remove(a):
    game = Path(a.game)
    md = mods_dir(game)
    _restore_all(game, md)
    (md / STATE).unlink(missing_ok=True)
    print("all mods removed; run again after deleting the .acxm files to keep "
          "them out")
    return _reindex(game, a.quiet)


def cmd_list(a):
    game = Path(a.game)
    md = mods_dir(game)
    if not md.is_dir():
        print(f"{md} does not exist yet -- create it and drop .acxm files in")
        return 0
    mods = _load_mods(md)
    if not mods:
        print(f"no .acxm files in {md}")
        return 0
    for m in mods:
        print(f"{Path(m.path).name}")
        print(f"   name    {m.name}")
        if m.author:
            print(f"   author  {m.author}")
        if m.info.get("description"):
            print(f"   about   {m.info['description']}")
        for e in m.entries:
            print(f"   -> {e.record:14s} {len(e.payload):9,} bytes  in {e.region}")
    state = md / STATE
    if state.is_file():
        try:
            applied = json.loads(state.read_text("utf-8")).get("mods", [])
            print(f"\napplied: {', '.join(x['name'] for x in applied) or 'none'}")
        except ValueError:
            pass
    return 0


def cmd_info(a):
    m = acxm.read(a.file)
    print(f"{Path(a.file).name}")
    for k, v in m.info.items():
        print(f"   {k:12s} {v}")
    for e in m.entries:
        print(f"   -> {e.record:14s} {len(e.payload):9,} bytes  in {e.region}"
              f"{'  (deflated in the archive)' if e.compress else ''}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("sync", help="apply everything in game/mods")
    p.add_argument("game", nargs="?", default="game")
    p.add_argument("--force", action="store_true",
                   help="re-apply even if nothing changed")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(fn=cmd_sync)

    p = sub.add_parser("remove", help="restore every modded asset")
    p.add_argument("game", nargs="?", default="game")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(fn=cmd_remove)

    p = sub.add_parser("list", help="what is in game/mods")
    p.add_argument("game", nargs="?", default="game")
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("info", help="what one .acxm contains")
    p.add_argument("file")
    p.set_defaults(fn=cmd_info)

    a = ap.parse_args(argv)
    try:
        return a.fn(a) or 0
    except (Fail, acxm.AcxmError, acxreindex.Fail) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
