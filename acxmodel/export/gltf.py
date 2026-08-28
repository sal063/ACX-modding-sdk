"""glTF 2.0 writer -- geometry, materials, textures, skinning, sockets, animation.

Written by hand rather than through a library so the mapping from the game's
concepts stays visible and this file does not add a dependency:

    bone table           -> nodes + a skin with inverseBindMatrices
    palette[+64]         -> the inverseBindMatrices accessor, transposed
    mesh batch           -> one mesh primitive, TRIANGLES, strips expanded
    VTYPE weights        -> JOINTS_0 / WEIGHTS_0, normalised
    batch +0x12          -> which PDW sub-image the material samples
    flags & 0x0F in 3..8 -> KHR_materials_unlit
    flags & 0x0400       -> a node of its own, extras.acx_conditional
    locator              -> a child node of its bone, extras.acx_kind
    .ANM clip            -> an animation, LINEAR, at 60 fps

Sockets are real nodes rather than custom properties, because a node survives a
round trip through every tool that reads glTF and an extra does not.

Interpolation is LINEAR because that is what `sub_1B2710` does between keys
(`sub_1B2D3C` nlerp for rotation, `sub_56058` linear for the rest). The array
path samples at `floorf(cursor)`, so STEP reproduces its quantisation exactly;
pass `interpolation="STEP"` for that. At integer frames the two agree.
"""

from __future__ import annotations

import base64
import json
import struct
from pathlib import Path

import numpy as np

from .. import convert
from .. import pdw as pdw_mod

COMPONENT = {"f4": 5126, "u4": 5125, "u2": 5123, "u1": 5121, "i2": 5122}


class _Buffer:
    def __init__(self):
        self.blob = bytearray()
        self.views = []
        self.accessors = []

    def _pad(self, alignment=4):
        while len(self.blob) % alignment:
            self.blob.append(0)

    def view(self, data: bytes, target: int | None = None,
             stride: int | None = None) -> int:
        self._pad()
        off = len(self.blob)
        self.blob += data
        v = {"buffer": 0, "byteOffset": off, "byteLength": len(data)}
        if target is not None:
            v["target"] = target
        if stride is not None:
            v["byteStride"] = stride
        self.views.append(v)
        return len(self.views) - 1

    def accessor(self, arr: np.ndarray, kind: str, target: int | None = None,
                 minmax: bool = False) -> int:
        arr = np.ascontiguousarray(arr)
        vi = self.view(arr.tobytes(), target)
        a = {"bufferView": vi,
             "componentType": COMPONENT[arr.dtype.str[1:]],
             "count": int(arr.shape[0]),
             "type": kind}
        if arr.dtype.kind == "u" and kind == "VEC4":
            pass
        if minmax:
            flat = arr.reshape(arr.shape[0], -1)
            a["min"] = [float(x) for x in flat.min(0)]
            a["max"] = [float(x) for x in flat.max(0)]
        self.accessors.append(a)
        return len(self.accessors) - 1


def _material_json(mat, tex_index: int | None, tint) -> dict:
    m = {"name": mat.name(), "doubleSided": True,
         "pbrMetallicRoughness": {"metallicFactor": 0.0, "roughnessFactor": 0.9}}
    pbr = m["pbrMetallicRoughness"]
    if tex_index is not None:
        pbr["baseColorTexture"] = {"index": tex_index}
    if mat.tinted and tint is not None:
        g = tint / 255.0
        pbr["baseColorFactor"] = [g, g, g, 1.0]
    # The nibble picks a row of the render-state table at 0x259ab0; see
    # pmd.BLEND_MODES. Nibble 2 -- blending off, alpha test ALWAYS -- is the
    # opaque one and covers most of every model.
    if mat.blended:
        m["alphaMode"] = "BLEND"
    elif mat.alpha_tested:
        # The GE test is GREATER against a reference of 0, so anything with a
        # non-zero alpha passes. A cutoff just above zero is the faithful
        # translation, not the usual 0.5.
        m["alphaMode"] = "MASK"
        m["alphaCutoff"] = 1.0 / 255.0
    else:
        m["alphaMode"] = "OPAQUE"
    if mat.unlit:
        m["extensions"] = {"KHR_materials_unlit": {}}
    m["extras"] = {
        "acx_flags": int(mat.flags),
        "acx_blend": int(mat.blend),
        "acx_subimage": int(mat.subimage),
        "acx_envmap": int(mat.envmap),
        "acx_conditional": bool(mat.conditional),
        "acx_force_unlit": bool(mat.flags & 0x0100),
        "acx_bit8000": bool(mat.flags & 0x8000),
    }
    return m


def build(model, scale: float = 1.0, interpolation: str = "LINEAR",
          include_conditional: bool = True, tint=None) -> tuple[dict, bytes]:
    """glTF JSON plus the binary chunk."""
    buf = _Buffer()
    g = {"asset": {"version": "2.0",
                   "generator": "acxmodel (Ace Combat X recompilation tools)"},
         "scenes": [{"nodes": [0]}], "scene": 0}

    bones = model.bones
    nb = len(bones)

    # -- nodes: 0 is the root holder, 1..nb are the bones ------------------
    nodes = [{"name": model.name, "children": []}]
    for b in bones:
        t, q, s = convert.decompose(b.local)
        t = convert.to_gltf_points(np.asarray(t)[None, :], scale)[0]
        q = convert.to_gltf_quaternion(q)[0]
        n = {"name": b.name or f"bone{b.index}",
             "translation": [float(x) for x in t],
             "rotation": [float(x) for x in q],
             "children": []}
        if abs(s - 1.0).max() > 1e-6:
            n["scale"] = [float(x) for x in s]
        nodes.append(n)
    for b in bones:
        parent = 0 if b.parent < 0 else b.parent + 1
        nodes[parent]["children"].append(b.index + 1)

    # -- sockets ----------------------------------------------------------
    for sock in model.sockets:
        # The locator's transform is relative to the node it rides on
        # (`sub_1B5940` post-multiplies by that node's world matrix), so making
        # it a child of the bone node reproduces it exactly.
        m = convert.to_gltf_matrix(sock.matrix, scale)
        nodes.append({
            "name": sock.name,
            "matrix": [float(x) for x in m.T.reshape(-1)],   # glTF is column-major
            "extras": {"acx_locator": True,
                       "acx_node": int(sock.bone),
                       "acx_bone": bones[sock.bone].name if bones else "",
                       # what `acx_node` was called before sub_1B5B8C was read
                       "acx_kind": int(sock.bone)},
        })
        nodes[sock.bone + 1]["children"].append(len(nodes) - 1)

    # -- textures ---------------------------------------------------------
    images, samplers, textures = [], [], []
    tex_for_sub: dict[int, int] = {}
    if model.texture is not None:
        samplers.append({"magFilter": 9729, "minFilter": 9987,
                         "wrapS": 10497, "wrapT": 10497})
        for sub in model.texture.images:
            png = pdw_mod.png_bytes(sub)
            vi = buf.view(png)
            images.append({"bufferView": vi, "mimeType": "image/png",
                           "name": f"{model.texture_name}#{sub.index}"})
            textures.append({"sampler": 0, "source": len(images) - 1})
            tex_for_sub[sub.index] = len(textures) - 1

    # -- materials and primitives ----------------------------------------
    materials, mat_index = [], {}
    prims_main, prims_cond = [], []
    for sm in model.meshes:
        if sm.material.conditional and not include_conditional:
            continue
        key = sm.material.key()
        if key not in mat_index:
            ti = tex_for_sub.get(sm.material.subimage)
            if ti is None and textures:
                ti = 0                    # a batch may name a sub-image the
                                          # file does not hold; fall back
            materials.append(_material_json(sm.material, ti, tint))
            mat_index[key] = len(materials) - 1

        pos = convert.to_gltf_points(sm.positions, scale)
        attrs = {"POSITION": buf.accessor(pos.astype(np.float32), "VEC3",
                                          34962, minmax=True)}
        if sm.normals is not None:
            nrm = convert.to_gltf_vectors(sm.normals)
            attrs["NORMAL"] = buf.accessor(nrm.astype(np.float32), "VEC3", 34962)
        if sm.uvs is not None:
            attrs["TEXCOORD_0"] = buf.accessor(
                sm.uvs.astype(np.float32), "VEC2", 34962)
        # JOINTS_0 indexes the skin's `joints` array, not the node array. Joint
        # j is node j+1 because node 0 is the holder, but that +1 belongs in
        # `skin.joints` and must not be applied here as well.
        attrs["JOINTS_0"] = buf.accessor(
            sm.joints.astype(np.uint16), "VEC4", 34962)
        attrs["WEIGHTS_0"] = buf.accessor(
            sm.weights.astype(np.float32), "VEC4", 34962)
        # The game draws CW front faces; glTF wants CCW.
        idx = buf.accessor(
            convert.flip_winding(sm.indices).reshape(-1).astype(np.uint32),
            "SCALAR", 34963)
        p = {"attributes": attrs, "indices": idx,
             "material": mat_index[key], "mode": 4}
        (prims_cond if sm.material.conditional else prims_main).append(p)

    # -- skin -------------------------------------------------------------
    ibm = np.zeros((nb, 4, 4), np.float32)
    for i, b in enumerate(bones):
        ibm[i] = convert.to_gltf_matrix(b.inverse_bind, scale).T
    skin = {"joints": [i + 1 for i in range(nb)],
            "inverseBindMatrices": buf.accessor(
                ibm.reshape(nb, 16), "MAT4"),
            "skeleton": 1}

    meshes, mesh_nodes = [], []
    if prims_main:
        meshes.append({"name": f"{model.name}", "primitives": prims_main})
        nodes.append({"name": model.name.rpartition(".")[0] or model.name,
                      "mesh": len(meshes) - 1, "skin": 0})
        mesh_nodes.append(len(nodes) - 1)
    if prims_cond:
        meshes.append({"name": f"{model.name}#conditional",
                       "primitives": prims_cond})
        nodes.append({"name": "conditional", "mesh": len(meshes) - 1, "skin": 0,
                      "extras": {"acx_conditional": True}})
        mesh_nodes.append(len(nodes) - 1)
    nodes[0]["children"] += mesh_nodes

    # -- animations -------------------------------------------------------
    animations = []
    for clip in model.clips:
        samplers_a, channels_a = [], []
        for bone_index, node in clip.channels.items():
            for path, track in (("translation", node.translation),
                                ("rotation", node.rotation),
                                ("scale", node.scale)):
                t = (track.frames.astype(np.float32) / clip.fps)
                if path == "rotation":
                    v = convert.to_gltf_quaternion(track.values)
                    kind = "VEC4"
                elif path == "translation":
                    v = convert.to_gltf_points(track.values, scale)
                    kind = "VEC3"
                else:
                    v = track.values.astype(np.float32)
                    kind = "VEC3"
                samplers_a.append({
                    "input": buf.accessor(np.ascontiguousarray(t), "SCALAR",
                                          minmax=True),
                    "output": buf.accessor(np.ascontiguousarray(v), kind),
                    "interpolation": interpolation})
                channels_a.append({"sampler": len(samplers_a) - 1,
                                   "target": {"node": bone_index + 1,
                                              "path": path}})
        if channels_a:
            animations.append({
                "name": clip.name, "samplers": samplers_a, "channels": channels_a,
                "extras": {"acx_frames": int(clip.frame_count),
                           "acx_fps": clip.fps,
                           "acx_loop": bool(clip.loops),
                           "acx_unmatched_nodes": clip.unmatched}})

    g["nodes"] = nodes
    g["meshes"] = meshes
    g["skins"] = [skin]
    if materials:
        g["materials"] = materials
    if images:
        g["images"] = images
        g["samplers"] = samplers
        g["textures"] = textures
    if animations:
        g["animations"] = animations

    g["bufferViews"] = buf.views
    g["accessors"] = buf.accessors
    g["buffers"] = [{"byteLength": len(buf.blob)}]
    if any(m.get("extensions", {}).get("KHR_materials_unlit") is not None
           for m in materials):
        g["extensionsUsed"] = ["KHR_materials_unlit"]
    if getattr(model, "blend", None) is not None:
        # The .MPD control-surface blend table (Anim_BlendEval, 0x1b1ce8).
        # Nothing in glTF expresses it, so it rides along as data a tool can
        # read back: which bones each rule drives, and the terms that map a
        # control input onto their pose.
        nodes[0].setdefault("extras", {})["acx_blend_rules"] = [
            {"nodes": s.nodes, "initial": s.initial, "rate": s.rate,
             "terms": [{"input": t.input_name, "op": t.op_name,
                        "lo": t.lo, "hi": t.hi,
                        "out": [t.out0, t.out1]} for t in s.terms]}
            for s in model.blend.slots]

    g["extras"] = {
        "acx_model": model.name,
        "acx_texture": model.texture_name,
        "acx_bounding_radius": float(model.radius),
        "acx_scale": scale,
        "acx_units": "model units" if scale == 1.0 else f"model units x {scale}",
    }

    # The mixer itself, not just a readable summary of it. It addresses bones
    # through the primary clip's node table, and aircraft do not share bone
    # names -- only BODY and HACH are common to all 41 -- so a model imported
    # onto a different aircraft has to bring its own or the rules waiting there
    # will name bones it does not have. Under a kilobyte.
    raw = getattr(model, "blend_raw", None)
    if raw:
        g["extras"]["acx_mpd"] = base64.b64encode(raw).decode()
        src = (model.clips[0].source
               if model.clips and model.clips[0].source is not None else None)
        g["extras"]["acx_mpd_nodes"] = ([n.name for n in src.nodes] if src
                                        else [b.name for b in model.bones])
    return g, bytes(buf.blob)


def write_glb(model, path, **kw) -> None:
    g, blob = build(model, **kw)
    js = json.dumps(g, separators=(",", ":")).encode("utf-8")
    js += b" " * (-len(js) % 4)
    bl = blob + b"\0" * (-len(blob) % 4)
    total = 12 + 8 + len(js) + 8 + len(bl)
    with open(path, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total))
        f.write(struct.pack("<II", len(js), 0x4E4F534A) + js)
        f.write(struct.pack("<II", len(bl), 0x004E4942) + bl)


def write_gltf(model, path, **kw) -> None:
    """Separate .gltf + .bin, for tools that prefer it."""
    path = Path(path)
    g, blob = build(model, **kw)
    binname = path.with_suffix(".bin").name
    g["buffers"] = [{"byteLength": len(blob), "uri": binname}]
    path.with_suffix(".bin").write_bytes(blob)
    path.write_text(json.dumps(g, indent=1), encoding="utf-8")


def write_embedded_gltf(model, path, **kw) -> None:
    g, blob = build(model, **kw)
    g["buffers"] = [{"byteLength": len(blob),
                     "uri": "data:application/octet-stream;base64,"
                            + base64.b64encode(blob).decode()}]
    Path(path).write_text(json.dumps(g, indent=1), encoding="utf-8")
