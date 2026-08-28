"""Finding the pieces this tool composes, without anyone hardcoding a path.

`acxmodel` lives in `docs/tools/` rather than beside `modding_tools/`, and the
recompilation repo may sit next to this checkout or one level up.  Both get
searched for, once, and the answer is cached -- an import that works only when
the cwd happens to be right is the kind of thing that wastes an afternoon.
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
    """The directory to put on `sys.path` so `import acxmodel` works."""
    for base in _candidates():
        for rel in ("docs/tools", "tools"):
            p = base / rel
            if (p / "acxmodel" / "__init__.py").is_file():
                return p
    raise LayoutError(
        "cannot find the acxmodel package. It ships as docs/tools/acxmodel; "
        "this looked in " + ", ".join(str(b) for b in _candidates()))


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
