"""Gate G9 -- run under Blender, not under plain Python.

    blender --background --factory-startup --python tools/io_scene_acx/check_roundtrip.py -- game

Two independent paths have to land in the same place:

  * the add-on builds Blender data straight from the `.PMD`, in Z-up;
  * `acxmodel.export.gltf` writes Y-up glTF, and Blender's own importer brings
    it back, applying its own Y-up to Z-up step.

They share only the parsers. If they agree, the axis and winding conventions in
`acxmodel/convert.py` are self-consistent and neither exporter is quietly
rotating anything.

Both are also compared against the source arrays directly, which is what tells
you *which* path is wrong when they disagree.

Two things this had to learn the hard way, both harness problems rather than
data problems:

  * Blender's glTF importer adds an icosphere as a custom bone shape and parks
    it in a hidden "glTF Special Collection". It is display furniture and must
    be skipped, or every model looks 42 vertices too big.
  * neither rounding nor sorting is a safe way to compare two vertex clouds.
    Rounding to a fixed number of decimals turns a last-bit difference into a
    whole-unit one when a value straddles a boundary; sorting is worse, because
    these models have many exactly-duplicated coordinates, so two orderings can
    disagree and then every element after the first divergence is compared
    against its neighbour -- which reported deviations of 90 units on data that
    matches to 1e-7. Compare **in order**, which is well defined here because
    both paths emit vertices in batch order.
"""

import os
import sys

import bpy
import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))

import io_scene_acx as addon                                    # noqa: E402

addon.register()
addon._ensure_reader()

from acxmodel import Archive, convert, scene                    # noqa: E402
from acxmodel.export import write_glb                           # noqa: E402

# Absolute, in model units. Positions run to about 70 units and go through
# float32 twice, so the noise floor is around 1e-5; 1e-2 is comfortably above
# it and far below anything that would be visible.
TOL = 1e-2


def _new_objects(before):
    for o in bpy.data.objects:
        if o.name in before or o.type != "MESH":
            continue
        if any("glTF" in c.name for c in o.users_collection):
            continue                                  # importer's bone shape
        yield o


def cloud(before):
    """Deformed vertices of every mesh added since `before`, in batch order.

    Both paths split the model the same way -- the airframe, and the
    conditional (gear / damage) batches -- and preserve batch order inside each
    object, so ordering the objects by vertex count makes the two comparable
    element by element.

    The mesh is read through the dependency graph, with the armature modifier
    evaluated, because the raw vertex positions are not the thing that has to
    match. Blender's glTF importer reorients bones with its `bone_heuristic`
    and bakes a compensating transform into the mesh, so a rudder bone whose
    direction it chose to change leaves its sixteen vertices somewhere else in
    the file while the deformed surface stays exactly where it was. What the
    user sees is the deformed surface; that is what this compares.
    """
    deps = bpy.context.evaluated_depsgraph_get()
    objs = sorted(_new_objects(before),
                  key=lambda o: (-len(o.data.vertices), o.name))
    pts = []
    for o in objs:
        ev = o.evaluated_get(deps)
        me = ev.to_mesh()
        try:
            mw = ev.matrix_world
            for v in me.vertices:
                w = mw @ v.co
                pts.append((w.x, w.y, w.z))
        finally:
            ev.to_mesh_clear()
    return np.array(pts, np.float64)


def drop(before):
    for o in [o for o in bpy.data.objects if o.name not in before]:
        bpy.data.objects.remove(o, do_unlink=True)


def source_cloud(model):
    groups = {}
    for sm in model.meshes:
        groups.setdefault(sm.material.conditional, []).append(
            convert.to_blender_points(sm.positions, 1.0))
    parts = [np.concatenate(v) for v in groups.values()]
    parts.sort(key=lambda a: -len(a))
    return np.concatenate(parts)


def compare(label, a, b):
    if a.shape != b.shape:
        return False, f"{label}: {a.shape[0]} vs {b.shape[0]} vertices"
    d = float(np.abs(a - b).max()) if len(a) else 0.0
    return d < TOL, f"{label}: max deviation {d:.6f}"


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    root = argv[0] if argv else "game"
    figs = [int(x) for x in argv[1:]] if len(argv) > 1 else None

    ar = Archive(root)
    if figs is None:
        figs = [i for i, _s, _l in scene.roster(ar)]
    out = os.path.join(os.environ.get("TEMP", "."), "acx_g9")
    os.makedirs(out, exist_ok=True)

    fails = 0
    for fig in figs:
        craft = scene.load_aircraft(ar, fig, with_clips=False)
        model = craft.model
        glb = os.path.join(out, f"g9_{fig:02d}.glb")
        write_glb(model, glb)
        src = source_cloud(model)

        before = {o.name for o in bpy.data.objects}
        addon.build_in_blender(model, f"direct{fig}", import_anim=False)
        direct = cloud(before)
        drop(before)

        before = {o.name for o in bpy.data.objects}
        bpy.ops.import_scene.gltf(filepath=glb)
        viagltf = cloud(before)
        drop(before)

        results = [compare("add-on vs source", direct, src),
                   compare("glTF   vs source", viagltf, src),
                   compare("add-on vs glTF  ", direct, viagltf)]
        ok = all(r[0] for r in results)
        fails += not ok
        print(f"{'ok  ' if ok else 'FAIL'} FIG{fig:02d} {craft.short_name:14s} "
              f"{len(src):5d} verts   "
              + "   ".join(r[1] for r in results))

    print(f"\nG9: {len(figs) - fails}/{len(figs)} aircraft agree")
    return 1 if fails else 0


if __name__ == "__main__":
    code = main()
    if bpy.app.background:
        sys.exit(code)
