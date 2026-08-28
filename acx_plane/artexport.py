"""Exporting an aircraft's art back out as glTF.

One file per level of detail rather than one file holding all of them, because
the levels do not share a skeleton -- `FIG02P` has 13 bones and `FIG02K` has one
-- so a merged file would need a skin per subtree and could not be imported back
through a pipeline that maps one glTF onto the levels it is told to cover.
Separate files round-trip; a merged one would only ever be a viewing artefact.

Each file carries that level's geometry, its skin, its mount points and every
clip bound to it.
"""

from __future__ import annotations

from pathlib import Path

from .paths import ensure_acxmodel

ensure_acxmodel()

from acxmodel import scene                              # noqa: E402
from acxmodel.export import gltf as gltf_out            # noqa: E402

#: Filename extension to writer.  `.glb` is self-contained, `.gltf` writes a
#: sidecar `.bin` next to it.
WRITERS = {".glb": gltf_out.write_glb, ".gltf": gltf_out.write_gltf}


class ExportError(Exception):
    pass


def writer_for(path) -> callable:
    ext = Path(path).suffix.lower()
    if ext not in WRITERS:
        raise ExportError(f"{ext or 'no extension'}: expected one of "
                          + ", ".join(sorted(WRITERS)))
    return WRITERS[ext]


def export_one(archive, row: int, lod: str, path, colour: int = 0) -> dict:
    """One level of detail to one file.  Returns what went into it."""
    craft = scene.load_aircraft(archive, row, lod, colour)
    m = craft.model
    writer_for(path)(m, str(path))
    return {"path": str(path), "lod": lod, "bones": len(m.bones),
            "triangles": m.triangle_count(), "sockets": len(m.sockets),
            "clips": len(m.clips)}


def export_all(archive, row: int, out_dir, colour: int = 0,
               ext: str = ".glb", lods=None, prefix: str = "") -> list:
    """Every level of detail this aircraft has, one file each.

    Files are named for the record they came from -- `FIG02P.glb`,
    `FIG02H.glb` -- so which file is which level is not a guess, and a level
    that fails to load is reported rather than skipping the rest.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    want = list(lods) if lods else scene.available_lods(archive, row)
    if not want:
        raise ExportError(f"FIG{row:02d} has no model on this disc")

    done, failed = [], []
    for lod in want:
        name = f"{prefix}FIG{row:02d}{lod}{ext}"
        try:
            done.append(export_one(archive, row, lod, out_dir / name, colour))
        except Exception as e:                                  # noqa: BLE001
            failed.append((lod, str(e)))
    if not done:
        raise ExportError("; ".join(f"{l}: {m}" for l, m in failed))
    return done, failed


def summary(done, failed) -> list:
    out = [f"{len(done)} level(s) of detail written"]
    for d in done:
        out.append(f"  {Path(d['path']).name:<16} {d['bones']:>3} bones  "
                   f"{d['triangles']:>6} tri  {d['sockets']:>3} mounts  "
                   f"{d['clips']} clip(s)")
    for lod, msg in failed:
        out.append(f"  ! {lod}: {msg}")
    return out
