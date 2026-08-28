"""OBJ + MTL. Static, bind pose, no skin -- the ten-minute sanity check.

Answers "is the geometry right" without any of glTF's ceremony.

**Vertices are written exactly as they are stored.** An earlier version of this
file put each vertex through its bone's world bind matrix, on the assumption
that a skinned vertex must be in bone space. It is not: the engine skins with
`palette[i] = inverseBind[i] * animated[i]` (`sub_1E24D8`), so at the bind pose
the matrix is `inverseBind * worldBind`, which is the identity -- the positions
are already in model space. Transforming them again displaced every control
surface on every aircraft, by up to 84 units on the FENRIR. `selftest`'s
`G8 OBJ positions are unmodified` is there so it cannot come back.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from .. import convert
from .. import pdw as pdw_mod


def write_obj(model, path, scale: float = 1.0, textures: bool = True) -> None:
    path = Path(path)
    mtl = path.with_suffix(".mtl")

    used: dict[tuple, str] = {}
    lines = [f"# {model.name} -- Ace Combat X, exported by acxmodel",
             f"# bounding radius {model.radius:.4f} model units",
             f"mtllib {mtl.name}"]
    vbase = 1
    for i, sm in enumerate(model.meshes):
        # The bind pose IS the stored position; see the module docstring.
        p = convert.to_gltf_points(sm.positions, scale)

        key = sm.material.key()
        if key not in used:
            used[key] = sm.material.name()
        lines.append(f"o {model.name.rpartition('.')[0]}_{i}_{used[key]}")
        for v in p:
            lines.append(f"v {v[0]:.6f} {v[1]:.6f} {v[2]:.6f}")
        if sm.uvs is not None:
            for uv in sm.uvs:
                lines.append(f"vt {uv[0]:.6f} {1.0 - uv[1]:.6f}")
        if sm.normals is not None:
            n = convert.to_gltf_vectors(sm.normals)
            for v in n:
                lines.append(f"vn {v[0]:.6f} {v[1]:.6f} {v[2]:.6f}")
        lines.append(f"usemtl {used[key]}")
        has_uv = sm.uvs is not None
        has_n = sm.normals is not None
        for tri in convert.flip_winding(sm.indices):
            f = []
            for k in tri:
                j = vbase + int(k)
                if has_uv and has_n:
                    f.append(f"{j}/{j}/{j}")
                elif has_uv:
                    f.append(f"{j}/{j}")
                elif has_n:
                    f.append(f"{j}//{j}")
                else:
                    f.append(str(j))
            lines.append("f " + " ".join(f))
        vbase += len(p)

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    mlines = [f"# {model.name}"]
    written = set()
    for sm in model.meshes:
        name = sm.material.name()
        if name in written:
            continue
        written.add(name)
        mlines += [f"newmtl {name}", "Ka 1 1 1", "Kd 1 1 1", "Ks 0 0 0",
                   "d 1.0", f"illum {1 if sm.material.unlit else 2}"]
        if textures and model.texture is not None:
            sub = sm.material.subimage
            if sub >= len(model.texture.images):
                sub = 0
            png = path.parent / f"{path.stem}_tex{sub}.png"
            if not png.exists():
                img = model.texture.images[sub]
                pdw_mod.write_png(png, img.width, img.height, img.rgba())
            mlines.append(f"map_Kd {png.name}")
            mlines.append(f"map_d {png.name}")
    mtl.write_text("\n".join(mlines) + "\n", encoding="utf-8")
