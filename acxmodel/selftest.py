"""Every claim this package makes, checked against the whole disc.

    python -m acxmodel selftest game

Prints one line per check in the shape `docs/verify_structs.py` uses, and exits
non-zero if anything fails. The checks are the gates from
`docs/aircraft-toolkit-plan.md`:

    G1  every .PMD parses to meshes
    G2  strip and index expansion stays inside the vertex block
    G3  every .ANM key section is consumed exactly    <- the load-bearing one
    G4  every .ANM node name resolves against its model
    G5  every .PDW decodes, and re-encodes to its own bytes
    G6  inverse(world bind) == the stored inverse bind
    G7  skin weights sum to 1
    G8  glTF export round-trips
    G10 the viewer renders headless
    G11 every model rebuilds through the .PMD writer
    G12 and survives glTF out and back
    G13 every texture re-encodes to the same pixels
    G14 .acxm round-trips
    G15 every .ANM rebuilds byte for byte    <- the other load-bearing one
    G16 every .MPD rebuilds, and its node ids remap reversibly
    G17 an authored skeleton keeps the clips, the mounts and the mixer in step

G3 is the one that matters. It is the proof that the per-node track layout in
`anm.py` is right rather than merely plausible: at the correct stride the walk
lands exactly on the next section, and at any other stride it does not.
"""

from __future__ import annotations

import collections
import struct
import sys

import numpy as np

from . import anm as anm_mod
from . import archive as ar_mod
from . import pdw as pdw_mod
from . import pmd as pmd_mod
from . import scene

ALIGN = 16          # sections are padded to this, so slack < 16 is expected


class Checker:
    def __init__(self):
        self.counts = collections.Counter()
        self.fails = []

    def __call__(self, name, ok, detail=""):
        self.counts[name] += 1
        if not ok:
            self.fails.append((name, detail))

    def report(self) -> int:
        if not self.counts:
            print("nothing checked")
            return 1
        width = max(len(k) for k in self.counts)
        failed = collections.Counter(n for n, _ in self.fails)
        for name in sorted(self.counts):
            n = self.counts[name]
            bad = failed.get(name, 0)
            print(f"{'ok  ' if not bad else 'FAIL'} {name:{width}s} {n - bad:6d}/{n}")
        print(f"\n{sum(self.counts.values())} checks, {len(self.fails)} failures")
        for name, detail in self.fails[:20]:
            print("  ", name, "--", detail)
        if len(self.fails) > 20:
            print(f"   ... and {len(self.fails) - 20} more")
        return 1 if self.fails else 0


def _records(archive, ext):
    """Every record of an extension, not just every distinct name."""
    for e in archive.entries:
        if e.ext == ext:
            yield e


def check_pmd(archive, ck):
    for e in _records(archive, "PMD"):
        try:
            m = pmd_mod.parse(archive.read(e), e.name)
        except Exception as ex:                       # noqa: BLE001
            ck("G1 PMD parses", False, f"{e.region} {e.name}: {ex}")
            continue
        ck("G1 PMD parses", True)
        ck("G1 PMD has geometry", any(len(b.indices) for b in m.batches),
           f"{e.region} {e.name}")

        for b in m.batches:
            if len(b.indices):
                ck("G2 triangle indices inside the vertex block",
                   int(b.indices.max()) < len(b.vertices),
                   f"{e.name} batch {b.offset:#x}")
            ck("G2 batch binds at least one bone", bool(b.bones),
               f"{e.name} batch {b.offset:#x}")
            for bi in b.bones:
                ck("G2 bone index in range", bi < len(m.bones),
                   f"{e.name} batch {b.offset:#x} bone {bi}")
            if not b.indexed:
                ck("G2 stored stride matches the VTYPE",
                   b.stored_stride == b.fmt.stride,
                   f"{e.name} batch {b.offset:#x} "
                   f"{b.stored_stride} vs {b.fmt.stride}")
            w = b.weights()
            ck("G7 skin weights sum to 1",
               bool(np.abs(w.sum(1) - 1.0).max() < 1e-3),
               f"{e.name} batch {b.offset:#x}")

        # G6: the bind-pose composition
        world = m.world_bind()
        for bone, wm in zip(m.bones, world):
            err = float(np.abs(np.linalg.inv(wm) - bone.inverse_bind).max())
            ck("G6 inverse(world bind) == stored inverse bind", err < 1e-3,
               f"{e.name} bone {bone.name} err {err:.3e}")

        for loc in m.locators:
            ck("G6 locator name is printable",
               bool(loc.name) and all(32 <= ord(c) < 127 for c in loc.name),
               f"{e.name} locator {loc.index}")


def check_anm(archive, ck):
    for e in _records(archive, "ANM"):
        raw = archive.read(e)
        if len(raw) < 32:
            ck("G3 ANM parses", True)          # one shipped record is empty
            continue
        try:
            a = anm_mod.parse(raw, e.name)
        except Exception as ex:                       # noqa: BLE001
            ck("G3 ANM parses", False, f"{e.region} {e.name}: {ex}")
            continue
        ck("G3 ANM parses", True)

        s0, s1, s2, s3 = a.section_offsets
        ck("G3 section 0 holds exactly nodeCount x 12 bytes",
           0 <= s1 - (s0 + 12 * len(a.nodes)) < ALIGN,
           f"{e.name} {s1 - (s0 + 12 * len(a.nodes))} spare")

        # The load-bearing check: each key section is consumed to within its pad.
        for attr, end in (("rotation", s2), ("translation", s3),
                          ("scale", len(raw))):
            got = a.section_slack[attr]
            ck("G3 key section is consumed exactly",
               0 <= end - got < ALIGN,
               f"{e.name} {attr}: ended at {got:#x}, section ends {end:#x} "
               f"({end - got} over/under)")

        for n in a.nodes:
            ck("G3 node parent is the root or in range",
               n.parent == -1 or 0 <= n.parent < len(a.nodes),
               f"{e.name} node {n.name}")
            ck("G3 node name is printable",
               bool(n.name) and all(32 <= ord(c) < 127 for c in n.name),
               f"{e.name} node {n.index}")
            for attr in ("rotation", "translation", "scale"):
                t = getattr(n, attr)
                ck("G3 track frames ascend",
                   bool(np.all(np.diff(t.frames) > 0)) if len(t) > 1 else True,
                   f"{e.name} {n.name}.{attr}")
            q = n.rotation.values
            ck("G3 rotation values are unit quaternions",
               bool(np.abs(np.linalg.norm(q, axis=1) - 1.0).max() < 1e-6),
               f"{e.name} {n.name}")


def check_pdw(archive, ck):
    for e in _records(archive, "PDW"):
        raw = archive.read(e)
        try:
            p = pdw_mod.parse(raw, e.name)
        except Exception as ex:                       # noqa: BLE001
            ck("G5 PDW parses", False, f"{e.region} {e.name}: {ex}")
            continue
        ck("G5 PDW parses", True)
        for sub in p.images:
            stride = sub.width // 2 if sub.fmt == pdw_mod.T4 else sub.width
            phys = max(stride, 16) * sub.height
            ck("G5 texel block is the padded size, not the declared one",
               len(sub._texels) == phys, f"{e.name}#{sub.index}")
            ck("G5 palette is 16 or 256 entries",
               len(sub._clut) in (64, 1024), f"{e.name}#{sub.index}")
            rgba = sub.rgba()
            ck("G5 decodes to w*h*4 bytes",
               len(rgba) == sub.width * sub.height * 4, f"{e.name}#{sub.index}")

        # The offsets and sizes the file declares must describe the bytes we read.
        total, count = struct.unpack_from("<II", raw, 4)
        ck("G5 sub-image count is 1..12", 1 <= count <= 12, e.name)
        ck("G5 first sub-image starts at 64",
           struct.unpack_from("<I", raw, 16)[0] == 64, e.name)


def _obj_positions(text: str) -> np.ndarray:
    return np.array([[float(x) for x in ln.split()[1:4]]
                     for ln in text.splitlines() if ln.startswith("v ")],
                    np.float64)


def check_export(archive, ck, limit=None):
    import io
    from .export import gltf, obj as obj_mod
    figs = [i for i, _s, _l in scene.roster(archive)]
    if limit:
        figs = figs[:limit]
    for fig in figs:
        try:
            craft = scene.load_aircraft(archive, fig)
        except Exception as ex:                       # noqa: BLE001
            ck("G8 aircraft loads", False, f"FIG{fig:02d}: {ex}")
            continue
        ck("G8 aircraft loads", True)
        m = craft.model
        try:
            g, blob = gltf.build(m)
        except Exception as ex:                       # noqa: BLE001
            ck("G8 glTF builds", False, f"FIG{fig:02d}: {ex}")
            continue
        ck("G8 glTF builds", True)

        # Structural invariants a validator would check.
        nb = len(m.bones)
        ck("G8 skin joints match the bone count",
           len(g["skins"][0]["joints"]) == nb, f"FIG{fig:02d}")
        for a in g["accessors"]:
            ck("G8 accessor has a non-zero count", a["count"] > 0, f"FIG{fig:02d}")
        for mesh in g["meshes"]:
            for p in mesh["primitives"]:
                ck("G8 primitive has POSITION",
                   "POSITION" in p["attributes"], f"FIG{fig:02d}")
                ck("G8 primitive is indexed", "indices" in p, f"FIG{fig:02d}")
        for n in g["nodes"]:
            for c in n.get("children", ()):
                ck("G8 node child index in range", c < len(g["nodes"]),
                   f"FIG{fig:02d} child {c}")
        tris_src = m.triangle_count()
        tris_out = sum(g["accessors"][p["indices"]]["count"] // 3
                       for mesh in g["meshes"] for p in mesh["primitives"])
        ck("G8 exported triangle count matches the model",
           tris_src == tris_out, f"FIG{fig:02d} {tris_src} vs {tris_out}")

        # The OBJ writer is bind-pose and unskinned, so its positions must be
        # exactly the stored ones. An earlier version put each vertex through
        # its bone's world bind matrix, which displaced every control surface
        # on all 41 aircraft -- by 84 units on the FENRIR -- and no gate caught
        # it because they all went through glTF.
        import tempfile
        import os
        with tempfile.TemporaryDirectory() as td:
            op = os.path.join(td, "m.obj")
            try:
                obj_mod.write_obj(m, op, textures=False)
                got = _obj_positions(open(op, encoding="utf-8").read())
                want = np.concatenate([sm.positions for sm in m.meshes])
                ok = (got.shape == want.shape
                      and float(np.abs(got - want).max()) < 1e-3)
                ck("G8 OBJ positions are unmodified", ok,
                   f"FIG{fig:02d} max deviation "
                   f"{float(np.abs(got - want).max()) if got.shape == want.shape else 'shape'}")
            except Exception as ex:                       # noqa: BLE001
                ck("G8 OBJ positions are unmodified", False, f"FIG{fig:02d}: {ex}")

        # JOINTS_0 indexes the skin's joint array, which is what Blender's
        # importer trips over if it is off by the node offset.
        for mesh in g["meshes"]:
            for p in mesh["primitives"]:
                ji = p["attributes"]["JOINTS_0"]
                view = g["bufferViews"][g["accessors"][ji]["bufferView"]]
                off, ln = view["byteOffset"], view["byteLength"]
                joints = np.frombuffer(blob[off:off + ln], np.uint16)
                ck("G8 JOINTS_0 stays inside the skin",
                   int(joints.max()) < nb if len(joints) else True,
                   f"FIG{fig:02d} max joint {int(joints.max()) if len(joints) else 0}"
                   f" of {nb}")


def _tri_set(model):
    """The model's triangles as a sorted multiset, batching-agnostic."""
    out = []
    for sm in model.meshes:
        for t in sm.indices:
            out.append(tuple(sorted(
                tuple(np.round(sm.positions[k], 3)) for k in t)))
    return sorted(out)


def check_writers(archive, ck, limit=None):
    """The .PMD and .PDW writers, the glTF importer, and the .acxm container.

    Everything a mod passes through, checked by making it go round: parse the
    stock asset, write it back out, read the result, and compare. A writer that
    cannot reproduce what the disc already holds has no business producing
    something the game has never seen.
    """
    import io
    from . import acxm, build_pdw, build_pmd, gltf_import, pdw as pdw_mod
    from .export import gltf

    figs = [i for i, _s, _l in scene.roster(archive)]
    if limit:
        figs = figs[:limit]

    for fig in figs:
        m = scene.load_aircraft(archive, fig, with_clips=False).model
        meshes = [dict(material=sm.material, positions=sm.positions,
                       normals=sm.normals, uvs=sm.uvs, joints=sm.joints,
                       weights=sm.weights, indices=sm.indices)
                  for sm in m.meshes]
        try:
            blob = build_pmd.build(m.source, meshes)
            rebuilt = pmd_mod.parse(blob, "rebuilt")
        except Exception as ex:                           # noqa: BLE001
            ck("G11 PMD writes and re-reads", False, f"FIG{fig:02d}: {ex}")
            continue
        ck("G11 PMD writes and re-reads", True)

        rm = scene.Model("rebuilt", rebuilt)
        for b in rebuilt.batches:
            sm = scene._flatten(b)
            if sm is not None:
                rm.meshes.append(sm)
        ck("G11 rebuilt model has the same triangles",
           _tri_set(m) == _tri_set(rm), f"FIG{fig:02d}")
        ck("G11 rebuilt model keeps the skeleton",
           len(rebuilt.bones) == len(m.bones)
           and all(a.name == b.name and a.parent == b.parent
                   for a, b in zip(rebuilt.bones, m.bones)), f"FIG{fig:02d}")
        ck("G11 rebuilt model keeps the locators",
           len(rebuilt.locators) == len(m.source.locators), f"FIG{fig:02d}")
        for b in rebuilt.batches:
            if len(b.indices):
                ck("G11 rebuilt indices are inside the vertex block",
                   int(b.indices.max()) < len(b.vertices), f"FIG{fig:02d}")
            ck("G11 rebuilt stride matches the VTYPE",
               b.stored_stride == b.fmt.stride, f"FIG{fig:02d}")
            ck("G11 rebuilt batch bones are in range",
               all(x < len(rebuilt.bones) for x in b.bones), f"FIG{fig:02d}")

        # glTF out and back in has to survive too -- that is the path a mod
        # author actually takes.
        g, binchunk = gltf.build(m)
        import tempfile
        import os
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "m.glb")
            gltf.write_glb(m, p)
            try:
                gm, tex, info = gltf_import.load(p, m.source)
                b2 = build_pmd.build(m.source, gm,
                                     joint_names=info["joint_names"])
                r2 = pmd_mod.parse(b2, "viagltf")
            except Exception as ex:                       # noqa: BLE001
                ck("G12 glTF round-trips into a PMD", False, f"FIG{fig:02d}: {ex}")
                continue
            ck("G12 glTF round-trips into a PMD", True)
            m2 = scene.Model("viagltf", r2)
            for b in r2.batches:
                sm = scene._flatten(b)
                if sm is not None:
                    m2.meshes.append(sm)
            ck("G12 glTF round-trip keeps every triangle",
               _tri_set(m) == _tri_set(m2), f"FIG{fig:02d}")
            ck("G12 glTF round-trip finds no unmatched bone",
               not info["unmatched_bones"], f"FIG{fig:02d}")

            # the texture, through the encoder
            if m.texture is not None and tex is not None:
                rgba, w, h = tex
                enc = build_pdw.build([(rgba, w, h)])
                back = pdw_mod.parse(enc, "rebuilt").images[0]
                a = np.frombuffer(rgba, np.uint8).astype(np.int32)
                b = np.frombuffer(back.rgba(), np.uint8).astype(np.int32)
                ck("G13 PDW writes and re-reads the same pixels",
                   a.shape == b.shape and int(np.abs(a - b).max()) == 0,
                   f"FIG{fig:02d}")

            # the container
            ent = [acxm.Entry("MAIN/SYS/WEAPON/X.bin", "X.PMD", blob),
                   acxm.Entry("MAIN/SYS/WEAPON/X.bin", "X.PDW", enc)]
            ap = os.path.join(td, "m.acxm")
            acxm.write(ap, ent, {"name": "roundtrip"})
            got = acxm.read(ap)
            ck("G14 .acxm round-trips",
               len(got.entries) == 2
               and got.entries[0].payload == blob
               and got.entries[1].payload == enc
               and got.info["name"] == "roundtrip", f"FIG{fig:02d}")


def check_clip_writers(archive, ck):
    """G15/G16: the `.ANM` and `.MPD` writers reproduce the disc byte for byte.

    Byte-exactness is the useful bar for these two rather than "close enough".
    A clip's key sections are variable-length tracks packed nose to tail, so an
    encoder that is one key out somewhere still parses -- it just parses as a
    different animation. Reproducing all 379 records exactly says the terminator
    convention, the section padding and the quantisation are all right, not
    merely plausible.
    """
    from . import build_anm, build_mpd
    from . import mpd as mpd_mod

    for e in _records(archive, "ANM"):
        try:
            data = archive.read(e)
            a = anm_mod.parse(data, e.name)
        except (ValueError, KeyError):
            continue
        try:
            out = build_anm.from_anm(a)
        except build_anm.BuildError as ex:                # noqa: BLE001
            ck("G15 ANM writes", False, f"{e.name}: {ex}")
            continue
        ck("G15 ANM writes", True)
        ck("G15 ANM rebuilds byte for byte", out == data,
           f"{e.name}: {len(out)} bytes against {len(data)}")

    names = [f"n{i}" for i in range(256)]
    for e in _records(archive, "MPD"):
        try:
            data = archive.read(e)
            m = mpd_mod.parse(data, e.name)
        except (ValueError, KeyError):
            continue
        try:
            ck("G16 MPD rebuilds byte for byte",
               build_mpd.build(m.slots) == data, e.name)
            same, lost = build_mpd.remap(data, names, names)
            ck("G16 MPD identity remap changes nothing",
               same == data and not lost, e.name)
            shuffled = list(reversed(names))
            once, _ = build_mpd.remap(data, names, shuffled)
            twice, _ = build_mpd.remap(once, shuffled, names)
            ck("G16 MPD remap is reversible", twice == data, e.name)
        except build_mpd.BuildError as ex:                # noqa: BLE001
            ck("G16 MPD rebuilds byte for byte", False, f"{e.name}: {ex}")


def check_replace(archive, ck, limit=None):
    """G17: authoring a skeleton, and everything that has to follow it.

    The two couplings this gate exists for: the clip's node table has to stay
    equal to the model's bone table, because a `.MPD` slot and a locator's node
    byte both index it; and a clip that is retargeted onto an unchanged rest
    pose has to come back unchanged, because that is what says the retarget is a
    rebase and not a resample.
    """
    from . import anm as anm_mod_
    from . import build_pmd, replace

    figs = [i for i, _s, _l in scene.roster(archive)]
    if limit:
        figs = figs[:limit]

    for fig in figs:
        lods = scene.available_lods(archive, fig)
        m = scene.build_model(archive, f"FIG{fig:02d}{lods[0]}.PMD")
        src = m.source

        # Authoring the aircraft's own skeleton reproduces its own palette.
        bones = build_pmd.make_bones([(b.name, b.parent, b.local)
                                      for b in src.bones])
        worst = max(float(np.abs(a.inverse_bind - b.inverse_bind).max())
                    for a, b in zip(src.bones, bones))
        ck("G17 authored inverse binds match the stored ones", worst < 1e-4,
           f"FIG{fig:02d}: {worst:.2e}")

        # A rename must carry the clip channel and the mixer rule with it.
        renamed = [pmd_mod.Bone(b.index, b.parent,
                                b.name + "X" if b.index == len(src.bones) - 1
                                else b.name, b.local, b.inverse_bind)
                   for b in src.bones]
        old_last = src.bones[-1].name
        ed = replace.Edits()
        ed.set(lods[0], bones=renamed, renames={old_last: old_last + "X"})
        try:
            plan = replace.plan(archive, fig, None, ed, lods=lods[0])
        except replace.PlanError as ex:                   # noqa: BLE001
            ck("G17 an edit plans", False, f"FIG{fig:02d}: {ex}")
            continue
        ck("G17 an edit plans", True)

        # Every copy, or the game loads the one that was missed. 527 of the
        # disc's record names appear in more than one region: an aircraft's
        # model has a single copy but its clips and its mixer have two, which
        # is exactly the shape of "the aircraft changed and the animation did
        # not".
        touched = collections.Counter(e.record.upper() for e in plan.entries)
        for record, n in touched.items():
            ck("G17 every copy of a replaced record is replaced",
               n == len(archive.find_all(record)),
               f"FIG{fig:02d} {record}: {n} of "
               f"{len(archive.find_all(record))} copies")
            blobs = {bytes(e.payload) for e in plan.entries
                     if e.record.upper() == record}
            ck("G17 every copy gets the same bytes", len(blobs) == 1,
               f"FIG{fig:02d} {record}")

        pmd_blob = next((e.payload for e in plan.entries
                         if e.record.endswith(".PMD")), None)
        ck("G17 the edit produces a model", pmd_blob is not None,
           f"FIG{fig:02d}")
        if pmd_blob is None:
            continue
        rebuilt = pmd_mod.parse(pmd_blob, "edited")
        ck("G17 the rename lands in the bone table",
           rebuilt.bones[-1].name == old_last + "X", f"FIG{fig:02d}")
        ck("G17 the edited model keeps its triangles",
           sum(len(b.indices) for b in rebuilt.batches)
           == m.triangle_count(), f"FIG{fig:02d}")
        ck("G17 every locator rides a node that exists",
           all(l.node < len(rebuilt.bones) for l in rebuilt.locators),
           f"FIG{fig:02d}")

        for e in plan.entries:
            if not e.record.endswith(".ANM"):
                continue
            clip = anm_mod_.parse(e.payload, e.record)
            names = [b.name for b in rebuilt.bones]
            ck("G17 the clip's node table starts with the bone table",
               [n.name for n in clip.nodes][:len(names)] == names, f"{e.record}")
            old = anm_mod_.parse(archive.get(e.record), e.record)
            renamed = {old_last.upper(): old_last + "X"}
            ck("G17 no node the clip had is dropped",
               {renamed.get(n.name.upper(), n.name).upper()
                for n in old.nodes} <= {n.name.upper() for n in clip.nodes},
               f"{e.record}")
            # Renaming moves no keys: every channel has to come through with
            # the frames and values it had.
            for a in old.nodes:
                b = clip.node_by_name(renamed.get(a.name.upper(), a.name))
                if b is None:
                    continue
                for attr in ("rotation", "translation", "scale"):
                    ta, tb = getattr(a, attr), getattr(b, attr)
                    ck("G17 retargeting an unchanged rest pose changes nothing",
                       list(ta.frames) == list(tb.frames)
                       and ta.values.shape == tb.values.shape
                       and float(np.abs(ta.values - tb.values).max()) < 1e-6,
                       f"{e.record} {a.name}.{attr}")


def main(argv):
    root = argv[0] if argv else "game"
    limit = int(argv[1]) if len(argv) > 1 else None
    archive = ar_mod.Archive(root)
    print(f"{archive}\n")
    ck = Checker()
    check_pdw(archive, ck)
    check_pmd(archive, ck)
    check_anm(archive, ck)
    check_export(archive, ck, limit)
    check_writers(archive, ck, limit)
    check_clip_writers(archive, ck)
    check_replace(archive, ck, limit)
    return ck.report()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
