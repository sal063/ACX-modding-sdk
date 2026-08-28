"""Matching bone and locator names across tools that decorate them.

Every part of the art pipeline binds by name: `build_pmd` maps joints to bones,
a locator names the bone it rides, `sub_1F10E4` looks a hardpoint up by name,
and a `.MPD` slot is renumbered by matching node names. Exact matching is
correct for a file this toolkit wrote and wrong for almost anything else,
because exporters decorate:

    Armature|ELVL      Blender, when the action is exported through the object
    Armature_ELVL
    mixamorig:ELVL     Mixamo
    Bone_ELVL          a rig built by hand
    ELVL.001           Blender's duplicate suffix
    ELVL_end           a tail bone appended by an importer

None of that changes which bone is meant, and an exact match drops all of it --
which shows up as a model that imports with its control surfaces dead, because
the mixer had nothing left to address.

Normalising is a **fallback**, never the first move: an exact match always
wins, and a normalised match is only accepted when it is unambiguous on both
sides. Two joints that normalise to the same thing are left alone rather than
being guessed between.
"""

from __future__ import annotations

import re

#: Prefixes an exporter puts in front of a bone name.
_PREFIX = re.compile(
    r"^(?:armature[|_:.]|mixamorig[:_]|bone[_:]|joint[_:]|jnt[_:]|def[_:])",
    re.I)

#: Blender's duplicate suffix, and the tail bones some importers append.
_SUFFIX = re.compile(r"(?:\.\d{3}|_end|_tip)$", re.I)


def normalise(name: str) -> str:
    """A name with exporter decoration removed, upper-cased.

    Applied repeatedly, because `Armature|mixamorig:ELVL.001` is all three at
    once.
    """
    s = (name or "").strip()
    for _ in range(4):
        before = s
        s = _PREFIX.sub("", s)
        s = _SUFFIX.sub("", s)
        if s == before:
            break
    return s.upper()


def align(incoming, target) -> dict:
    """`{incoming name: target name}` for the ones that clearly mean the same.

    Exact matches first. A normalised match is added only where the normalised
    form picks out exactly one name on each side, so nothing is guessed between
    two candidates. Names with no match are absent from the result -- a caller
    that wants "everything, matched or not" should say so itself.
    """
    target = list(target)
    by_exact = {}
    for t in target:
        by_exact.setdefault((t or "").upper(), t)

    norm_target: dict = {}
    for t in target:
        norm_target.setdefault(normalise(t), []).append(t)

    incoming = list(incoming)
    norm_in: dict = {}
    for n in incoming:
        norm_in.setdefault(normalise(n), []).append(n)

    out = {}
    for n in incoming:
        hit = by_exact.get((n or "").upper())
        if hit is not None:
            out[n] = hit
            continue
        key = normalise(n)
        cands = norm_target.get(key, [])
        if len(cands) == 1 and len(norm_in.get(key, [])) == 1:
            out[n] = cands[0]
    return out


def describe(mapping: dict) -> list:
    """The renames worth telling someone about -- the ones that changed."""
    return [f"{k} -> {v}" for k, v in sorted(mapping.items()) if k != v]
