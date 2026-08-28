"""Turning a `Project` into something the runtime loads.

Two shapes come out of here and they are not alternatives, they are for
different audiences:

  * a **mod folder**, `game/mods/<name>/{assets,new,scripts}` -- what
    `runtime/hle/modloader.c` reads.  A file in `assets/` replaces a record the
    disc has, at any size; a file in `new/` adds one the disc never had; a
    `.lua` in `scripts/` runs and reloads when it changes.  Nothing is written
    to `game/cdi`, so removing the folder removes the mod completely.
  * an **`.acxm`**, which is one file to send someone and which `acxmods.py`
    installs into the archive proper.

The payload convention is the same for both and it is the one thing that is
easy to get wrong: a file is the asset **as the engine registers it** -- past
the record's size dword and already inflated if the original was `DEF.`
wrapped.  `acxrec.py extract` produces exactly that, and so does everything
here.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import lua as lua_mod
from .catalog import Catalog
from .paths import ensure_acxmodel

ensure_acxmodel()

from acx_rec import record                                    # noqa: E402
from acxmodel import Archive, acxm, replace as replace_mod    # noqa: E402
from acxmodel import build_pdw, gltf_import                   # noqa: E402


class BuildError(Exception):
    pass


@dataclass
class Output:
    """What a build produced, so the UI can show it without guessing."""
    root: Path | None = None
    assets: dict = field(default_factory=dict)      # record -> bytes
    new: dict = field(default_factory=dict)
    scripts: dict = field(default_factory=dict)     # filename -> text
    acxm_entries: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    actions: list = field(default_factory=list)     # (record, what happened)

    def total_bytes(self) -> int:
        return (sum(len(v) for v in self.assets.values())
                + sum(len(v) for v in self.new.values()))

    def summary(self) -> list:
        out = [f"{len(self.assets)} replacement(s), {len(self.new)} new "
               f"record(s), {len(self.scripts)} script(s), "
               f"{self.total_bytes():,} bytes"]
        out += [f"  {r:<16} {w}" for r, w in self.actions]
        out += [f"  ! {w}" for w in self.warnings]
        return out


def build(project, archive: Archive | None = None) -> Output:
    """Everything the project implies, in memory.  Nothing is written yet."""
    cat: Catalog = project.catalog
    ar = archive or Archive(cat.game, stock=True)
    out = Output()

    # -- the tables -------------------------------------------------------
    pl = project.pl_param_payload()
    if pl != cat.pl_param:
        out.assets["PL_PARAM.PRM"] = pl
        n = sum(len(v) for v in project.stat_edits.values())
        grew = len(pl) != len(cat.pl_param)
        out.actions.append(("PL_PARAM.PRM",
                            f"{n} field(s)" + (", grown for a new slot" if grew
                                               else "")))
    for rec, data in project.mmes_payloads().items():
        out.assets[rec] = data
        out.actions.append((rec, f"{len(project.names)} name(s)"))
    for rec, data in project.menu_payloads().items():
        out.assets[rec] = data
        out.actions.append((rec, "one more list entry"))

    # -- a new row needs its own asset set --------------------------------
    if project.mode == "new-slot":
        _clone_assets(out, ar, project)

    # -- the art ----------------------------------------------------------
    # A glTF usually carries its own baseColorTexture, and an explicit PNG is
    # a deliberate override of it. Quantising both and writing one over the
    # other would be a slow way to get the same answer, so the import drops
    # its texture for any level of detail a skin already covers.
    skinned = {l for s in project.skins for l in s.lods}
    for art in project.art:
        want_tex = art.texture and not set(art.lods) <= skinned
        _add_art(out, ar, project, art, want_tex)
    for skin in project.skins:
        _add_skin(out, ar, project, skin)
    if project.sockets:
        _add_sockets(out, ar, project)

    # -- the description --------------------------------------------------
    # Before the script, which needs to know which languages got a bank.
    if project.mode == "new-slot":
        _add_description(out, project)

    # -- the script -------------------------------------------------------
    if project.emit_lua:
        roster = len(_roster_after(project))
        out.scripts[f"{project.name}.lua"] = lua_mod.emit(project, roster)
        out.actions.append((f"{project.name}.lua",
                            "the runtime half" if project.mode == "new-slot"
                            else "live stat access"))
    return out


def _add_description(out: Output, project) -> None:
    """The hangar blurb, as a bank per language that the mod owns outright.

    Skipped when the project has no text of its own -- the script then points
    the lookup at the donor's entry, which is correct for an aircraft that
    started as a copy of it."""
    if not project.description:
        project.description_banks = {}
        return
    from . import description as desc

    d = desc.build(project.catalog.game, project.fig, project.donor,
                   project.description)
    for lang, payload in d.banks.items():
        rec = desc.BANK_NAME.format(lang=lang)
        out.new[rec] = payload
        project.description_banks[lang] = rec
    if d.authored:
        out.actions.append(("description",
                            "%d language(s): %s" % (len(d.authored),
                                                    " ".join(d.authored))))
    for lang in d.borrowed:
        out.warnings.append(f"description: {lang} keeps the donor's words")
    out.warnings += [f"description: {n}" for n in d.notes]


#: Every prefix an aircraft's records are named with.  `sub_69F34` builds the
#: first four; the sound bank, the gallery art and the hangar thumbnail follow
#: the same `%02d` from the same row index.
ASSET_PREFIXES = ("FIG", "B_FIG", "GL_FIG", "KK_FIG")


def _clone_assets(out: Output, ar, project) -> None:
    """Give a new row its own FIG##* set, in `new/`.

    An aircraft is its row index: `sub_69F34` builds `fig%02dp.PMD`,
    `fig%02dp_%d.PDW`, `fig%02dp00.ANM` and `fig%02d.MPD` straight from it, so
    row 42 asks for records the disc does not have and gets nothing.

    `adding-aircraft.md` treats that as needing twelve new regions and an
    `acxreindex.py addregion` that has never been written. It does not: a
    record only has to be *findable by name*, and `mods/<name>/new/` exists
    precisely to add names the disc never had. `modloader.c` appends a registry
    entry, allocates a resource id from 4096 up, and -- the part that matters
    for models and textures -- calls `CDI_OnResourceRegistered` itself for
    class 0 and class 1, so a cloned `.PMD` reaches the model manager exactly
    as a disc one would.

    So the whole set is copied under the new number. 47 records for FIG40,
    every name inside the registry's 16-byte field.
    """
    src, dst = project.art_source, project.fig
    if src == dst:
        return
    seen = set()
    n = 0
    for rel, rec in record.iter_records(project.catalog.game):
        name = rec.name.upper()
        new = _renumber(name, src, dst)
        if new is None or new in seen:
            continue
        seen.add(new)
        if len(new) >= 16:
            out.warnings.append(f"{new} is too long for the registry's "
                                f"16-byte name field; skipped")
            continue
        out.new[new] = rec.payload()
        n += 1
    if n:
        out.actions.append((f"FIG{dst:02d}*",
                            f"{n} record(s) cloned from FIG{src:02d} into new/"))
    else:
        out.warnings.append(f"FIG{src:02d} has no records to clone; the new "
                            f"row will have no model")


def _renumber(name: str, src: int, dst: int):
    """`FIG40P.PMD` -> `FIG42P.PMD`, for every prefix an aircraft uses.

    Longest prefix first, so `B_FIG40` is not matched as `FIG40` with a stray
    `B_` left in front of it."""
    for p in sorted(ASSET_PREFIXES, key=len, reverse=True):
        head = f"{p}{src:02d}"
        if name.startswith(head):
            return f"{p}{dst:02d}" + name[len(head):]
    return None


def _roster_after(project) -> list:
    """The hangar order the mod will produce, so the script knows its length."""
    from acx_fmt import schema
    t = schema.get("PL_PARAM.PRM")
    pl = project.pl_param_payload()
    out = []
    for i in range(t.rows(pl)):
        pos = t.read_row(pl, i).get("hangar_order", 0)
        if pos == -1:
            break
        if pos > 0:
            out.append((pos, i))
    return sorted(out)


# ---------------------------------------------------------------------------
# art
# ---------------------------------------------------------------------------

def _art_rows(project):
    """(row the art is read from, row it is written to).

    For a replacement both are the row being replaced.  For a new slot the
    geometry is read from whichever aircraft is being borrowed from and written
    to the new row, whose records `_clone_assets` has already created -- so an
    import overrides the clone rather than replacing the donor's own aircraft.
    """
    if project.mode == "new-slot":
        return project.art_source, project.fig
    return project.fig, project.fig


def _emit_art(out: Output, project, record: str, payload: bytes) -> str:
    """Route one produced record, renaming it when the rows differ."""
    src, dst = _art_rows(project)
    if src == dst:
        out.assets[record] = payload
        return record
    renamed = _renumber(record, src, dst) or record
    out.new[renamed] = payload
    return renamed


def _add_art(out: Output, ar, project, art, want_texture: bool = True) -> None:
    """One glTF, through the pipeline `replace.plan` already implements.

    The interesting decision is which level of detail gets what, and
    `resolve_lods` makes it: `G` is the landing gear and `F` a marker, so the
    default is the four that are the aircraft.
    """
    src, dst = _art_rows(project)
    from acxmodel import scene, pmd as pmd_mod
    donor_rec = f"FIG{src:02d}{art.lods[0]}.PMD"
    donor = pmd_mod.parse(ar.get(donor_rec), donor_rec)
    imported = gltf_import.load(art.path, donor, scale=art.scale, fit=art.fit)

    # An animation that does not arrive is the failure that reads as "the
    # importer ignored my file", so it is always reported.
    info = imported[2] if isinstance(imported, tuple) and len(imported) > 2 else {}
    name = Path(art.path).name
    if info.get("clips_on_donor_skeleton"):
        out.warnings.append(
            f"{name}: no skin in the file, so its animation was read against "
            f"FIG{src:02d}'s bones by name")
    if info.get("animations_dropped"):
        out.warnings.append(
            f"{name}: {info['animations_dropped']} animation(s) dropped -- "
            f"nothing they animate matches a bone of FIG{src:02d}")
    if info.get("unmatched_bones"):
        out.warnings.append(
            f"{name}: {len(info['unmatched_bones'])} joint(s) FIG{src:02d} "
            f"does not have: {', '.join(info['unmatched_bones'][:4])}")

    plan = replace_mod.plan(ar, src, imported,
                            lods="".join(art.lods),
                            skeleton=art.skeleton,
                            animation=art.animation,
                            sockets=art.sockets,
                            geometry=art.geometry,
                            texture=want_texture)
    for e in plan.entries:
        rec = _emit_art(out, project, e.record, e.payload)
        out.acxm_entries.append(acxm.Entry(e.region, rec, e.payload))
    out.actions += ([(_renumber(r, src, dst) or r, w) for r, w in plan.actions]
                    if src != dst else plan.actions)
    out.warnings += plan.warnings


def preview_records(project, ar) -> dict:
    """`(records, warnings)` for the art this project would build, keyed by the
    record the viewport asks for.

    The same pipeline the build runs, so what the viewport draws is what will
    ship.  The keys are renamed back to the source row because the viewport
    loads a new slot's art through the row it was borrowed from -- the new
    row's records do not exist on the disc to be loaded.
    """
    out = Output()
    skinned = {l for sk in project.skins for l in sk.lods}
    for art in project.art:
        try:
            _add_art(out, ar, project, art,
                     bool(art.texture) and not set(art.lods) <= skinned)
        except Exception as e:                                  # noqa: BLE001
            out.warnings.append(f"{Path(art.path).name}: {e}")
    for skin in project.skins:
        try:
            _add_skin(out, ar, project, skin)
        except Exception as e:                                  # noqa: BLE001
            out.warnings.append(f"{Path(skin.path).name}: {e}")
    if project.sockets:
        try:
            _add_sockets(out, ar, project)
        except Exception as e:                                  # noqa: BLE001
            out.warnings.append(f"sockets: {e}")

    src, dst = _art_rows(project)
    recs = {}
    for table in (out.assets, out.new):
        for rec, payload in table.items():
            key = rec if src == dst else (_renumber(rec, dst, src) or rec)
            recs[key.upper()] = payload
    return recs, list(out.warnings)


class PreviewArchive:
    """The stock archive with the project's own art laid over it.

    The override goes on `read`, not only on `get`, because that is the funnel:
    `get` resolves a name and reads it, `get_by_rid` resolves an id and reads
    it, and `glob` hands back entries the caller reads itself.  Overriding only
    `get` left anything found by `glob` -- which is how `load_aircraft`
    discovers an aircraft's clips -- reading the stock bytes, so an imported
    animation never reached the clip player.
    """

    def __init__(self, base, overrides: dict):
        self._base = base
        self._over = overrides

    def read(self, entry):
        got = self._over.get(str(getattr(entry, "name", "")).upper())
        return got if got is not None else self._base.read(entry)

    def get(self, name, region=None):
        got = self._over.get(str(name).upper())
        if got is not None:
            return got
        return self._base.get(name, region)

    def __getattr__(self, k):
        return getattr(self._base, k)


def _add_skin(out: Output, ar, project, skin) -> None:
    """One PNG into every `.PDW` it should stand in for.

    `build_pdw` quantises to a 256-entry palette with alpha carried as a fourth
    dimension, because these textures use alpha for canopy glass and for the
    cut-outs on ordnance and a quantiser that ignores it collapses an opaque
    and a transparent pixel of the same colour into one entry.
    """
    from acxmodel import scene
    src, dst = _art_rows(project)
    rgba, w, h = build_pdw.from_png(skin.path)
    blob = build_pdw.build([(rgba, w, h)])
    for lod in skin.lods:
        cols = scene.available_colours(ar, src, lod)
        want = cols if skin.colour is None else [skin.colour]
        for c in want:
            rec = f"FIG{src:02d}{lod}_{c}.PDW"
            if not ar.find(rec):
                continue
            out_rec = _emit_art(out, project, rec, blob)
            for e in ar.find_all(rec):
                out.acxm_entries.append(acxm.Entry(e.region, out_rec, blob))
            out.actions.append((out_rec, f"{w}x{h} skin"))


def _add_sockets(out: Output, ar, project) -> None:
    """Hardpoint edits, rebuilt into the `.PMD` they belong to.

    A hardpoint name is not decoration: `sub_1F10E4` looks one up by name and
    `WEP12_00` is the rail for row 12 of WPN_PRM, so the loadout and the mount
    table have to agree.  Everything here goes through `build_pmd` with the
    donor's own skeleton, so nothing downstream -- clips, mixer, weights --
    has to move.
    """
    from acxmodel import build_pmd, pmd as pmd_mod, scene
    src_fig, dst_fig = _art_rows(project)
    by_lod = {}
    for s in project.sockets:
        by_lod.setdefault(s.lod.upper(), []).append(s)
    for lod, edits in by_lod.items():
        rec = f"FIG{src_fig:02d}{lod}.PMD"
        entry = ar.find(rec)
        if entry is None:
            out.warnings.append(f"{rec} is not on the disc; sockets skipped")
            continue
        model = scene.build_model(ar, rec)
        src = model.source
        names = [b.name for b in src.bones]
        locs = list(src.locators)
        for e in edits:
            i = next((k for k, l in enumerate(locs)
                      if l.name.upper() == e.name.upper()), None)
            if e.delete:
                if i is not None:
                    locs.pop(i)
                continue
            node = 0
            if e.bone:
                node = next((k for k, n in enumerate(names)
                             if n.upper() == e.bone.upper()), 0)
            elif i is not None:
                node = locs[i].node
            loc = pmd_mod.Locator(0, node, e.name[:11], tuple(e.position),
                                  tuple(e.rotation))
            if i is None:
                locs.append(loc)
            else:
                locs[i] = loc
        locs = [pmd_mod.Locator(k, l.node, l.name, l.position, l.rotation)
                for k, l in enumerate(locs)]
        blob = build_pmd.build(src, build_pmd.meshes_from(model),
                               locators=locs, joint_names=names)
        out_rec = _emit_art(out, project, rec, blob)
        for e in ar.find_all(rec):
            out.acxm_entries.append(acxm.Entry(e.region, out_rec, blob))
        out.actions.append((out_rec, f"{len(locs)} mount points"))


# ---------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------

def write_mod(out: Output, mods_dir, name: str, clean: bool = True) -> Path:
    """`mods/<name>/{assets,new,scripts}` -- the layout modloader.c walks."""
    root = Path(mods_dir) / name
    if clean and root.exists():
        _clean(root)
    for sub, table in (("assets", out.assets), ("new", out.new)):
        if not table:
            continue
        d = root / sub
        d.mkdir(parents=True, exist_ok=True)
        for rec, data in table.items():
            (d / rec).write_bytes(data)
    if out.scripts:
        d = root / "scripts"
        d.mkdir(parents=True, exist_ok=True)
        for fn, text in out.scripts.items():
            (d / fn).write_text(text, encoding="utf-8")
    out.root = root
    return root


def _clean(root: Path) -> None:
    """Only the three directories this tool owns, so a hand-written README or
    a screenshot in the mod folder survives a rebuild."""
    for sub in ("assets", "new", "scripts"):
        p = root / sub
        if p.is_dir():
            shutil.rmtree(p)


def write_acxm(out: Output, path, project) -> Path:
    """One file to send someone.  Table edits ride along with the art."""
    from acxmodel import Archive
    ar = Archive(project.catalog.game, stock=True)
    entries = list(out.acxm_entries)
    have = {(e.region, e.record) for e in entries}
    for rec, data in out.assets.items():
        for e in ar.find_all(rec):
            if (e.region, rec) not in have:
                entries.append(acxm.Entry(e.region, rec, data))
    if not entries:
        raise BuildError("nothing to pack")
    acxm.write(path, entries, {
        "name": project.name,
        "author": project.author,
        "tool": "acxplane",
        "target": f"FIG{project.fig:02d}",
        "mode": project.mode,
        "records": [f"{r}: {w}" for r, w in out.actions],
    })
    return Path(path)
