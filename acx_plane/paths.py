"""Finding the pieces this tool composes, without hardcoding a path.

`acxmodel` ships inside this checkout.  It is also searched for beside it, so a
tree that still keeps it in `docs/tools/` keeps working, and the recompilation
repo may sit next to this checkout or one level up.  The answer is cached.
"""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent                      # modding_tools/


class LayoutError(Exception):
    pass


@lru_cache(maxsize=1)
def _candidates() -> list[Path]:
    """Directories that might hold `docs/` and the recompilation repo."""
    out = []
    for base in (TOOLS.parent, TOOLS.parent.parent, Path.cwd(),
                 Path.cwd().parent):
        if base not in out:
            out.append(base)
    return out


@lru_cache(maxsize=1)
def find_acxmodel() -> Path:
    """The directory to put on `sys.path` so `import acxmodel` works.

    The copy in this checkout wins, so a tree that also has an older one under
    `docs/tools/` does not shadow it."""
    if (TOOLS / "acxmodel" / "__init__.py").is_file():
        return TOOLS
    for base in _candidates():
        for rel in ("docs/tools", "tools"):
            p = base / rel
            if (p / "acxmodel" / "__init__.py").is_file():
                return p
    raise LayoutError(
        "cannot find the acxmodel package; it ships in this repository. "
        "Looked beside this file and in " +
        ", ".join(str(b) for b in _candidates()))


def ensure_acxmodel() -> None:
    p = str(find_acxmodel())
    if p not in sys.path:
        sys.path.insert(0, p)
    t = str(TOOLS)
    if t not in sys.path:
        sys.path.insert(0, t)


@lru_cache(maxsize=1)
def repo_root() -> Path | None:
    """The recompilation checkout, if one is nearby.

    Only needed for `gen-c` and for writing straight into `game/mods`; every
    other capability works from a game tree alone, so this returns None rather
    than raising."""
    for base in _candidates():
        for name in ("Ace-Combat-X-Recompilation", "."):
            p = (base / name).resolve()
            if (p / "runtime" / "hle" / "modloader.c").is_file():
                return p
    return None


def default_game() -> Path | None:
    """A `game/` tree to open when the user has not named one."""
    root = repo_root()
    if root and (root / "game" / "cdi").is_dir():
        return root / "game"
    for base in _candidates():
        p = base / "game"
        if (p / "cdi").is_dir():
            return p
    return None
