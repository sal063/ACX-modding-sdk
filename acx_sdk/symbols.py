"""Read acx_symbols.json and answer the questions tools actually ask.

The one rule this package exists to enforce: nothing outside it may write a
guest address down.  A tool, a mod, or a runtime header names a symbol; this
resolves it.  When a different dump is targeted, a new json retargets
everything at once instead of every consumer breaking separately.

Two facts get merged in from the recompilation itself, because the json alone
cannot know them:

  * whether a function is in `generated/dispatch.c`, which is what decides
    whether the runtime can reach it through recomp_lookup at all -- both to
    override it and to call it;
  * how many functions the recompiler emitted, which is smaller than the
    number IDA found (IDA sees 5,462; the recompiler emits 5,292), so a
    symbol can be real and still have no C behind it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_JSON = HERE / "acx_symbols.json"

# Set by the exporter; asserted rather than assumed, see load().
GUEST_BASE = 0x08804000

HOOK_KINDS = ("indirect", "mixed", "direct", "orphan")


class SdkError(Exception):
    pass


def _load_strings():
    """The string table, from the ignored sidecar, or [] when it is absent."""
    import json as _json
    import os as _os
    p = _os.path.join(_os.path.dirname(__file__), "acx_strings.json")
    if not _os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as fp:
        return _json.load(fp).get("strings", [])


class Symbols:
    def __init__(self, doc: dict):
        self.doc = doc
        self.guest_base = doc["guest_base"]
        self.functions = doc["functions"]
        self.globals = doc["globals"]
        # Lifted out of the binary, so they ship separately and are not
        # in the repository; see acx_strings.json.
        self.strings = doc.get("strings") or _load_strings()
        self.stubs = doc["stubs"]
        self.segments = doc["segments"]
        self._by_name = {f["name"]: f for f in self.functions}
        self._by_name.update({g["name"]: g for g in self.globals})
        self._fn_by_guest = {f["guest"]: f for f in self.functions}
        self._gl_by_guest = {g["guest"]: g for g in self.globals}

    # -- lookup ---------------------------------------------------------

    def guest(self, name: str) -> int:
        """The runtime address of a named symbol.  Raises rather than
        returning a plausible-looking zero."""
        s = self._by_name.get(name)
        if s is None:
            raise SdkError(f"no symbol named {name!r}")
        return s["guest"]

    def func(self, key):
        """A function by name, guest address, or IDA address."""
        if isinstance(key, str):
            f = self._by_name.get(key)
            if f is not None and "hook" in f:
                return f
            raise SdkError(f"no function named {key!r}")
        f = self._fn_by_guest.get(key)
        if f is None:
            f = self._fn_by_guest.get(key + self.guest_base)
        if f is None:
            raise SdkError(f"no function at {key:#x}")
        return f

    def at(self, addr: int):
        """Whatever lives at an address, guest or IDA, exact or containing."""
        if addr < self.guest_base:
            addr += self.guest_base
        hit = self._fn_by_guest.get(addr) or self._gl_by_guest.get(addr)
        if hit:
            return hit
        for f in self.functions:
            if f["guest"] <= addr < f["guest"] + f["size"]:
                return dict(f, offset=addr - f["guest"])
        return None

    def search(self, pattern: str, what="all"):
        rx = re.compile(pattern, re.I)
        out = []
        if what in ("all", "functions"):
            out += [f for f in self.functions if rx.search(f["name"])]
        if what in ("all", "globals"):
            out += [g for g in self.globals if rx.search(g["name"])]
        if what in ("all", "strings"):
            out += [s for s in self.strings if rx.search(s["text"])]
            if not self.strings and what == "strings":
                raise SymbolError(
                    "no string table: it is extracted from the game binary, so "
                    "it is not distributed. Re-run acx_sdk/ida_export.py to "
                    "produce acx_sdk/acx_strings.json.")
        return out

    def hookable(self, kind="indirect", named_only=False):
        out = [f for f in self.functions if f["hook"] == kind]
        if named_only:
            out = [f for f in out if f["named"]]
        return out

    def named_functions(self):
        return [f for f in self.functions if f["named"]]

    def named_globals(self):
        return [g for g in self.globals if g["named"]]

    # -- merged from the recompilation ----------------------------------

    def merge_dispatch(self, dispatch_c: Path) -> int:
        """Mark every function the recompiler emitted and put in the table.

        A function that is not here cannot be reached by recomp_lookup, so it
        can be neither overridden nor called from the runtime, whatever its
        cross-references say."""
        text = Path(dispatch_c).read_text(encoding="utf-8", errors="replace")
        body = text.split("g_func_addr", 1)
        if len(body) < 2:
            raise SdkError(f"{dispatch_c} has no g_func_addr table")
        addrs = {int(m, 16) for m in
                 re.findall(r"0x([0-9a-fA-F]{8})u", body[1].split("};", 1)[0])}
        n = 0
        for f in self.functions:
            hit = f["guest"] in addrs
            f["recompiled"] = hit
            n += hit
        return n


def apply_overlay(doc: dict, path: Path) -> int:
    """Names this project established that the IDA database does not carry.

    The docs name a great many functions -- Res_GetByName, CDI_LoadRegion --
    that are still `sub_XXXXXX` in the IDB, and that knowledge should not be
    lost every time the export is regenerated, nor should applying it require
    writing to somebody's working database.  So it is a file, applied here,
    and each name carries the evidence for it."""
    if not path.is_file():
        return 0
    ov = json.loads(path.read_text(encoding="utf-8"))
    if ov.get("schema") != 1:
        raise SdkError(f"{path}: schema {ov.get('schema')}, expected 1")
    n = 0
    for key, table in (("functions", doc["functions"]),
                       ("globals", doc["globals"])):
        want = {int(k, 16): v for k, v in ov.get(key, {}).items()}
        for sym in table:
            hit = want.pop(sym["ida"], None)
            if not hit:
                continue
            if sym["name"] != hit["name"]:
                sym["ida_name"] = sym["name"]
                sym["name"] = hit["name"]
            sym["named"] = True
            sym["source"] = "overlay"
            sym["why"] = hit.get("why", "")
            n += 1
        for ea in want:
            raise SdkError(f"{path}: {key} entry {ea:#x} matches no symbol -- "
                           f"the export and the overlay disagree about where "
                           f"things are")
    return n


def load(path=None, dispatch_c=None, overlay=True) -> Symbols:
    path = Path(path or DEFAULT_JSON)
    if not path.is_file():
        raise SdkError(
            f"{path} is not there -- regenerate it with IDA open on "
            f"EBOOT.elf:\n    py_exec_file acxsdk/ida_export.py")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc.get("schema") != 1:
        raise SdkError(f"{path}: schema {doc.get('schema')}, this build "
                       f"understands 1")
    if doc["guest_base"] != GUEST_BASE:
        raise SdkError(f"{path}: guest base {doc['guest_base']:#x} is not the "
                       f"{GUEST_BASE:#x} runtime/cpu/pspreco.h uses")
    if overlay:
        doc["overlay_applied"] = apply_overlay(doc, HERE / "names.overlay.json")
    s = Symbols(doc)
    if dispatch_c:
        s.merge_dispatch(dispatch_c)
    return s
