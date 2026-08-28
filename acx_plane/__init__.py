"""acx_plane -- the aircraft workbench behind `acxplane.py`.

One place to build an aircraft: its stats, its loadout, its skin, its model,
its animation, and the mod folder that carries all of that into the game.

Nothing here re-implements a format.  The layers underneath already exist and
this is the composition of them:

    modding_tools/acx_fmt     the schema-driven tables -- PL_PARAM, WPN_PRM,
                              GUN_PRM, MMES, WND_PRM, WND_ITEM.  A field is
                              described once, in TOML, and this reads that
                              description rather than carrying a second copy.
    modding_tools/acx_rec     the record stream, so a payload can be pulled out
                              of the disc exactly as the engine registers it.
    docs/tools/acxmodel       .PMD/.PDW/.ANM/.MPD readers and writers, the glTF
                              importer and the `.acxm` container.
    runtime/hle/modloader.c   what the mod folder means: assets/ replaces,
                              new/ adds, scripts/ runs.

The GUI is a shell over this package and every capability here works headless,
which is what `acxplane.py --selftest` exercises.
"""

from __future__ import annotations

from .paths import find_acxmodel, repo_root          # noqa: F401

__all__ = ["find_acxmodel", "repo_root"]
__version__ = "1.0.0"
