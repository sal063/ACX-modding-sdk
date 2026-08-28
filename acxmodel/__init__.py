"""acxmodel -- read Ace Combat X models, textures and animations.

    from acxmodel import Archive, aircraft
    ar = Archive("game")
    craft = aircraft.load(ar, 2)          # FIG02, the F-22
    craft.export_gltf("f22.glb")

The parsers are the library and everything else is a shell over them:
`tools/acxmodelview.py` is a viewer, `tools/io_scene_acx` a Blender add-on, and
`python -m acxmodel` a CLI. All of them go through `scene.Aircraft`.

Formats are documented in `docs/formats/`; where this code knows something that
document does not, the module header says which function in `EBOOT.elf` it came
from.
"""

from .archive import Archive, ArchiveError, Entry     # noqa: F401

__version__ = "1.0.0"
__all__ = ["Archive", "ArchiveError", "Entry"]
