"""Blender add-on: import Ace Combat X aircraft straight out of the game data.

Install `tools/io_scene_acx` as an add-on (or run `python tools/make_addon.py`
to build a zip with the reader vendored in), then:

    File > Import > Ace Combat X aircraft (game/cdi)

Point it at an extracted `game/` directory -- the same one the recompilation
runs from -- and pick an aircraft. There is nothing to unpack first: the add-on
reads the record stream, inflates the `DEF.` wrapper, and decodes the `.PMD`,
`.PDW` and `.ANM` itself.

What it builds:

    armature      one bone per .PMD bone, rest pose from the matrix palette
    meshes        one object, one material slot per batch material
    vertex groups the batch bone bindings, weights normalised
    materials     Principled BSDF, base colour and alpha from the .PDW
    empties       one per locator, parented to its bone, oriented Rx*Ry*Rz
    actions       one per .ANM clip, at 60 fps, pushed to NLA tracks

The rest pose is frame 0 of the aircraft's own clip: an `.ANM` track holds the
bone's absolute parent-relative transform rather than a delta, and frame 0
reproduces the bind pose exactly. So a pose bone's basis is
`bindLocal^-1 * animatedLocal`, which is the identity on frame 0.
"""

bl_info = {
    "name": "Ace Combat X aircraft (.PMD / .PDW / .ANM)",
    "author": "Ace Combat X recompilation tools",
    "version": (1, 0, 0),
    "blender": (3, 6, 0),
    "location": "File > Import > Ace Combat X aircraft",
    "description": "Import aircraft, textures, sockets and animation from an "
                   "extracted game/cdi tree",
    "category": "Import-Export",
}

import os
import sys
import traceback

import bpy
from bpy.props import (BoolProperty, EnumProperty, FloatProperty, IntProperty,
                       StringProperty)
from bpy.types import Operator
from bpy_extras.io_utils import ImportHelper
from mathutils import Matrix


def _ensure_reader():
    """Find `acxmodel`: vendored beside this file, or in the repo's tools/."""
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.path.join(here, "_vendor"), os.path.dirname(here)):
        if os.path.isdir(os.path.join(cand, "acxmodel")) and cand not in sys.path:
            sys.path.insert(0, cand)
    import acxmodel                                          # noqa: F401
    return acxmodel


# -- helpers ----------------------------------------------------------------

def _mat(m4):
    """Column-major numpy 4x4 -> mathutils.Matrix."""
    return Matrix([[float(x) for x in row] for row in m4])


def _image_from_subimage(name, sub):
    img = bpy.data.images.get(name)
    if img is not None:
        return img
    img = bpy.data.images.new(name, sub.width, sub.height, alpha=True)
    rgba = sub.rgba()
    w, h = sub.width, sub.height
    # Blender's pixel buffer starts at the bottom-left; the decoder gives
    # top-down rows, so flip.
    px = [0.0] * (w * h * 4)
    inv = 1.0 / 255.0
    for y in range(h):
        src = (h - 1 - y) * w * 4
        dst = y * w * 4
        row = rgba[src:src + w * 4]
        for i in range(w * 4):
            px[dst + i] = row[i] * inv
    img.pixels.foreach_set(px)
    img.pack()
    return img


def _make_material(name, mat, image):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    out = nt.nodes.get("Material Output")

    if mat.unlit and bsdf is not None:
        nt.nodes.remove(bsdf)
        bsdf = nt.nodes.new("ShaderNodeEmission")
        bsdf.location = (-200, 0)
        nt.links.new(bsdf.outputs[0], out.inputs["Surface"])
    elif bsdf is not None:
        for key, val in (("Metallic", 0.0), ("Roughness", 0.85),
                         ("Specular IOR Level", 0.3)):
            if key in bsdf.inputs:
                bsdf.inputs[key].default_value = val

    if image is not None:
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = image
        tex.interpolation = "Closest" if max(image.size) <= 64 else "Linear"
        tex.location = (-600, 0)
        base = "Base Color" if "Base Color" in bsdf.inputs else "Color"
        nt.links.new(tex.outputs["Color"], bsdf.inputs[base])
        if "Alpha" in bsdf.inputs:
            nt.links.new(tex.outputs["Alpha"], bsdf.inputs["Alpha"])

    # The low nibble picks a row of the render-state table at 0x259ab0; see
    # acxmodel.pmd.BLEND_MODES. Nibble 2 -- blending off, alpha test ALWAYS --
    # is the opaque one and is most of every model.
    if mat.blended:
        blend, shadow = "BLEND", "HASHED"
    elif mat.alpha_tested:
        blend, shadow = "CLIP", "CLIP"
    else:
        blend, shadow = "OPAQUE", "OPAQUE"
    if hasattr(m, "blend_method"):
        m.blend_method = blend
    if hasattr(m, "shadow_method"):
        m.shadow_method = shadow
    if hasattr(m, "surface_render_method"):          # Blender 4.2+ / EEVEE Next
        m.surface_render_method = "BLENDED" if mat.blended else "DITHERED"
    if hasattr(m, "alpha_threshold"):
        m.alpha_threshold = 1.0 / 255.0
    m.use_backface_culling = False

    m["acx_flags"] = int(mat.flags)
    m["acx_blend"] = int(mat.blend)
    m["acx_subimage"] = int(mat.subimage)
    m["acx_envmap"] = int(mat.envmap)
    m["acx_conditional"] = bool(mat.conditional)
    m["acx_bit8000"] = bool(mat.flags & 0x8000)
    return m


# -- the build --------------------------------------------------------------

def build_in_blender(model, name, scale=1.0, import_anim=True,
                     import_sockets=True, split_conditional=True,
                     bone_length=0.0):
    import numpy as np
    from acxmodel import convert

    coll = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(coll)

    # -- armature, rest pose from the matrix palette
    arm_data = bpy.data.armatures.new(f"{name}_rig")
    arm_obj = bpy.data.objects.new(f"{name}_rig", arm_data)
    coll.objects.link(arm_obj)
    view = bpy.context.view_layer
    view.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")

    world = model.world_bind()
    if bone_length <= 0.0:
        lo, hi = model.bounds()
        bone_length = max(float(np.linalg.norm(hi - lo)) * 0.04, 1e-3) * scale

    ebones = []
    for b, wm in zip(model.bones, world):
        eb = arm_data.edit_bones.new(b.name or f"bone{b.index}")
        eb.head = (0.0, 0.0, 0.0)
        eb.tail = (0.0, bone_length, 0.0)
        eb.matrix = _mat(convert.to_blender_matrix(wm, scale))
        ebones.append(eb)
    for b, eb in zip(model.bones, ebones):
        if b.parent >= 0:
            eb.parent = ebones[b.parent]
    bone_names = [eb.name for eb in ebones]
    bpy.ops.object.mode_set(mode="OBJECT")

    # -- textures and materials
    images = {}
    if model.texture is not None:
        for sub in model.texture.images:
            images[sub.index] = _image_from_subimage(
                f"{model.texture_name}#{sub.index}", sub)

    groups = {}
    for cond in ((False, True) if split_conditional else (False,)):
        meshes = [sm for sm in model.meshes
                  if (sm.material.conditional == cond) or not split_conditional]
        if not meshes:
            continue
        obj_name = name if not cond else f"{name}_conditional"
        me = bpy.data.meshes.new(obj_name)
        obj = bpy.data.objects.new(obj_name, me)
        coll.objects.link(obj)

        verts, faces, uvs, mat_of_face = [], [], [], []
        slot_of_key, vgroups = {}, []
        base = 0
        for sm in meshes:
            key = sm.material.key()
            if key not in slot_of_key:
                mat = _make_material(f"{name}_{sm.material.name()}",
                                     sm.material,
                                     images.get(sm.material.subimage)
                                     or (next(iter(images.values()), None)))
                me.materials.append(mat)
                slot_of_key[key] = len(me.materials) - 1
            slot = slot_of_key[key]

            p = convert.to_blender_points(sm.positions, scale)
            verts.extend(p.tolist())
            tris = convert.flip_winding(sm.indices)
            for t in tris:
                faces.append((base + int(t[0]), base + int(t[1]), base + int(t[2])))
                mat_of_face.append(slot)
                if sm.uvs is not None:
                    for k in t:
                        u, v = sm.uvs[int(k)]
                        uvs.append((float(u), 1.0 - float(v)))
                else:
                    uvs.extend([(0.0, 0.0)] * 3)
            for vi in range(len(p)):
                for slot_i in range(sm.weights.shape[1]):
                    w = float(sm.weights[vi, slot_i])
                    if w <= 0.0:
                        continue
                    bn = bone_names[int(sm.joints[vi, slot_i])]
                    vgroups.append((bn, base + vi, w))
            base += len(p)

        me.from_pydata(verts, [], faces)
        me.update()
        if me.polygons:
            me.polygons.foreach_set("material_index", mat_of_face)
            uv = me.uv_layers.new(name="UVMap")
            uv.data.foreach_set("uv", [c for pair in uvs for c in pair])
        me.update()
        try:
            me.shade_smooth()
        except AttributeError:
            for poly in me.polygons:
                poly.use_smooth = True

        for bn in bone_names:
            obj.vertex_groups.new(name=bn)
        acc = {}
        for bn, vi, w in vgroups:
            acc.setdefault(bn, []).append((vi, w))
        for bn, items in acc.items():
            vg = obj.vertex_groups[bn]
            for vi, w in items:
                vg.add([vi], w, "REPLACE")

        obj.parent = arm_obj
        mod = obj.modifiers.new("Armature", "ARMATURE")
        mod.object = arm_obj
        obj["acx_conditional"] = cond
        if cond:
            obj.hide_set(True)
            obj.hide_render = True
        groups[cond] = obj

    # -- sockets
    if import_sockets:
        for s in model.sockets:
            e = bpy.data.objects.new(s.name, None)
            e.empty_display_type = "ARROWS"
            e.empty_display_size = bone_length * 1.5
            coll.objects.link(e)
            e.parent = arm_obj
            e.parent_type = "BONE"
            e.parent_bone = bone_names[s.bone]
            # A bone parent puts the child at the bone's TAIL, so undo that.
            bone = arm_obj.data.bones[bone_names[s.bone]]
            world_socket = _mat(convert.to_blender_matrix(
                s.matrix @ world[s.bone], scale))
            e.matrix_parent_inverse = (
                bone.matrix_local @ Matrix.Translation((0, bone.length, 0))
            ).inverted()
            e.matrix_basis = bone.matrix_local.inverted() @ world_socket
            e["acx_locator"] = True
            e["acx_node"] = int(s.bone)
            e["acx_bone"] = bone_names[s.bone]

    # -- animation
    if import_anim and model.clips:
        arm_obj.animation_data_create()
        bind_local = {b.index: b.local for b in model.bones}
        for clip in model.clips:
            act = bpy.data.actions.new(clip.name)
            act.use_fake_user = True
            arm_obj.animation_data.action = act
            _slot(arm_obj, act)
            bpy.ops.object.mode_set(mode="POSE")
            for bi, node in clip.channels.items():
                pb = arm_obj.pose.bones.get(bone_names[bi])
                if pb is None:
                    continue
                pb.rotation_mode = "QUATERNION"
                inv_rest = np.linalg.inv(bind_local[bi])
                frames = sorted({int(f) for t in (node.rotation, node.translation,
                                                  node.scale) for f in t.frames})
                for f in frames:
                    a = convert.compose(node.translation.sample(f),
                                        node.rotation.sample(f),
                                        node.scale.sample(f))
                    basis = _mat(convert.to_blender_matrix(inv_rest @ a, 1.0))
                    loc, rot, sca = basis.decompose()
                    pb.location = loc * scale
                    pb.rotation_quaternion = rot
                    pb.scale = sca
                    pb.keyframe_insert("location", frame=f)
                    pb.keyframe_insert("rotation_quaternion", frame=f)
                    pb.keyframe_insert("scale", frame=f)
            bpy.ops.object.mode_set(mode="OBJECT")
            act["acx_frames"] = int(clip.frame_count)
            act["acx_loop"] = bool(clip.loops)
            act["acx_unmatched"] = ", ".join(clip.unmatched)
        # Leave the aircraft's own clip selected.
        arm_obj.animation_data.action = bpy.data.actions.get(model.clips[0].name)
        _slot(arm_obj, arm_obj.animation_data.action)
        bpy.context.scene.render.fps = 60
        bpy.context.scene.frame_start = 0
        bpy.context.scene.frame_end = max(c.frame_count for c in model.clips)

    arm_obj["acx_model"] = model.name
    arm_obj["acx_texture"] = model.texture_name
    arm_obj["acx_radius"] = float(model.radius)
    return arm_obj


def _slot(obj, action):
    """Blender 4.4+ slotted actions need a slot assigned to animate."""
    ad = obj.animation_data
    if action is None or not hasattr(action, "slots"):
        return
    try:
        if not action.slots:
            action.slots.new(id_type="OBJECT", name=obj.name)
        ad.action_slot = action.slots[0]
    except (AttributeError, TypeError, RuntimeError):
        pass


# -- operators --------------------------------------------------------------

_ROSTER_CACHE = {}


def _roster_items(self, context):
    path = self.filepath or self.directory
    key = os.path.abspath(path or ".")
    if key in _ROSTER_CACHE:
        return _ROSTER_CACHE[key]
    items = []
    try:
        acxmodel = _ensure_reader()
        from acxmodel import scene
        ar = acxmodel.Archive(key)
        for i, short, long in scene.roster(ar):
            items.append((str(i), f"FIG{i:02d}  {short or '?'}", long))
    except Exception:                                        # noqa: BLE001
        items = [("0", "(point at a game/ directory)", "")]
    _ROSTER_CACHE[key] = items
    return items


class ACX_OT_import_aircraft(Operator, ImportHelper):
    bl_idname = "import_scene.acx_aircraft"
    bl_label = "Import Ace Combat X aircraft"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ""
    use_filter_folder = True
    directory: StringProperty(subtype="DIR_PATH")

    aircraft: EnumProperty(name="Aircraft", items=_roster_items)
    lod: EnumProperty(
        name="Detail", default="P",
        items=[(c, c, {"P": "the one the player flies",
                       "H": "high detail",
                       "K": "low detail",
                       "A": "cutscene actor",
                       "G": "with landing gear",
                       "F": "far / lowest"}.get(c, ""))
               for c in ("P", "H", "K", "A", "G", "F")])
    colour: IntProperty(name="Colour variant", default=0, min=0, max=7)
    scale: FloatProperty(name="Scale", default=1.0, min=1e-4,
                         description="1.0 is raw model units; 0.2 is metres")
    import_anim: BoolProperty(name="Animation", default=True)
    import_sockets: BoolProperty(name="Sockets (locators)", default=True)
    split_conditional: BoolProperty(
        name="Separate gear / damage parts", default=True,
        description="Batches with material flag 0x400 draw only when the "
                    "object's state word has the same bit; keep them apart")

    def draw(self, context):
        lay = self.layout
        lay.prop(self, "aircraft")
        lay.prop(self, "lod")
        lay.prop(self, "colour")
        lay.separator()
        lay.prop(self, "scale")
        lay.prop(self, "import_anim")
        lay.prop(self, "import_sockets")
        lay.prop(self, "split_conditional")

    def execute(self, context):
        root = self.directory or os.path.dirname(self.filepath)
        try:
            acxmodel = _ensure_reader()
            from acxmodel import scene
            ar = acxmodel.Archive(root)
            fig = int(self.aircraft)
            lods = scene.available_lods(ar, fig)
            lod = self.lod if self.lod in lods else (lods[0] if lods else "P")
            craft = scene.load_aircraft(ar, fig, lod, self.colour,
                                        with_clips=self.import_anim)
            build_in_blender(craft.model,
                             f"FIG{fig:02d}_{craft.short_name or 'aircraft'}",
                             scale=self.scale,
                             import_anim=self.import_anim,
                             import_sockets=self.import_sockets,
                             split_conditional=self.split_conditional)
        except Exception as e:                               # noqa: BLE001
            traceback.print_exc()
            self.report({"ERROR"}, f"{type(e).__name__}: {e}")
            return {"CANCELLED"}
        self.report({"INFO"}, f"imported FIG{int(self.aircraft):02d}")
        return {"FINISHED"}


class ACX_OT_import_record(Operator, ImportHelper):
    """Any .PMD on the disc: ships, weapons, buildings, superweapons."""

    bl_idname = "import_scene.acx_record"
    bl_label = "Import Ace Combat X model by name"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ""
    use_filter_folder = True
    directory: StringProperty(subtype="DIR_PATH")

    record: StringProperty(name="Record", default="SEA00A0.PMD",
                           description="a .PMD record name, e.g. WEP98A.PMD")
    texture: StringProperty(name="Texture", default="",
                            description="a .PDW record; blank to guess by name")
    scale: FloatProperty(name="Scale", default=1.0, min=1e-4)
    import_sockets: BoolProperty(name="Sockets (locators)", default=True)

    def execute(self, context):
        root = self.directory or os.path.dirname(self.filepath)
        try:
            acxmodel = _ensure_reader()
            from acxmodel import scene
            ar = acxmodel.Archive(root)
            rec = self.record.upper()
            tex = self.texture.upper() or None
            if tex is None:
                stem = rec.rpartition(".")[0]
                for cand in (f"{stem}.PDW", f"{stem}_0.PDW"):
                    if ar.find(cand):
                        tex = cand
                        break
            model = scene.build_model(ar, rec, tex)
            build_in_blender(model, rec.rpartition(".")[0], scale=self.scale,
                             import_anim=False,
                             import_sockets=self.import_sockets)
        except Exception as e:                               # noqa: BLE001
            traceback.print_exc()
            self.report({"ERROR"}, f"{type(e).__name__}: {e}")
            return {"CANCELLED"}
        return {"FINISHED"}


def _menu_aircraft(self, context):
    self.layout.operator(ACX_OT_import_aircraft.bl_idname,
                         text="Ace Combat X aircraft (game/cdi)")


def _menu_record(self, context):
    self.layout.operator(ACX_OT_import_record.bl_idname,
                         text="Ace Combat X model by name (.PMD)")


_CLASSES = (ACX_OT_import_aircraft, ACX_OT_import_record)


def register():
    for c in _CLASSES:
        bpy.utils.register_class(c)
    bpy.types.TOPBAR_MT_file_import.append(_menu_aircraft)
    bpy.types.TOPBAR_MT_file_import.append(_menu_record)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(_menu_record)
    bpy.types.TOPBAR_MT_file_import.remove(_menu_aircraft)
    for c in reversed(_CLASSES):
        bpy.utils.unregister_class(c)


if __name__ == "__main__":
    register()
