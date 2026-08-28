"""Writing a `.PDW` back out: RGBA in, swizzled CLUT texture out.

`pdw.py` reads them; this makes one. The awkward part is not the container, it
is that the PSP has no truecolour texture format worth using here -- everything
the game ships is 4- or 8-bit indexed -- so an imported RGBA image has to be
quantised down to 256 colours (or 16) first.

The quantiser is a straight median cut with the alpha channel carried along as
a fourth dimension. That matters: these textures use alpha for canopy glass and
for the cut-outs on ordnance, and a quantiser that ignores it produces a
palette where an opaque and a transparent pixel of the same colour collapse
into one entry.

Alpha is written through unchanged, 0..255. That is `.PDW`'s convention and it
is not the 0..128 one `CLT.md` describes for the standalone palettes.
"""

from __future__ import annotations

import struct

import numpy as np

from . import pdw as pdw_mod


class BuildError(Exception):
    pass


def _median_cut(pixels: np.ndarray, want: int) -> np.ndarray:
    """`pixels` (N,4) uint8 -> a palette of at most `want` RGBA entries."""
    uniq, counts = np.unique(pixels.reshape(-1, 4), axis=0, return_counts=True)
    if len(uniq) <= want:
        return uniq.astype(np.uint8)

    # Weight the spread by how often a colour actually occurs, so a large flat
    # area is not out-voted by a handful of stray pixels.
    boxes = [(uniq.astype(np.int32), counts)]
    while len(boxes) < want:
        # split the box with the greatest weighted extent
        best, best_span = -1, -1.0
        for i, (cols, cnt) in enumerate(boxes):
            if len(cols) < 2:
                continue
            span = float((cols.max(0) - cols.min(0)).max()) * float(np.log1p(cnt.sum()))
            if span > best_span:
                best, best_span = i, span
        if best < 0:
            break
        cols, cnt = boxes.pop(best)
        axis = int((cols.max(0) - cols.min(0)).argmax())
        order = np.argsort(cols[:, axis], kind="stable")
        cols, cnt = cols[order], cnt[order]
        half = np.searchsorted(np.cumsum(cnt), cnt.sum() / 2.0, side="right") + 1
        half = min(max(half, 1), len(cols) - 1)
        boxes.append((cols[:half], cnt[:half]))
        boxes.append((cols[half:], cnt[half:]))

    out = []
    for cols, cnt in boxes:
        w = cnt.astype(np.float64)
        out.append(np.rint((cols * w[:, None]).sum(0) / w.sum()))
    return np.clip(np.array(out), 0, 255).astype(np.uint8)


def _map_to_palette(pixels: np.ndarray, palette: np.ndarray) -> np.ndarray:
    """Nearest palette entry per pixel, in chunks so a 512x512 stays in cache."""
    n = len(pixels)
    out = np.zeros(n, np.uint8)
    pal = palette.astype(np.int32)
    step = 65536
    for i in range(0, n, step):
        px = pixels[i:i + step].astype(np.int32)
        d = ((px[:, None, :] - pal[None, :, :]) ** 2).sum(2)
        out[i:i + step] = d.argmin(1).astype(np.uint8)
    return out


def swizzle(src: bytes, pitch: int, height: int) -> bytearray:
    """The inverse of `pdw.unswizzle`: 16-byte wide, 8-row tall blocks."""
    out = bytearray(pitch * height)
    bx_count = pitch // 16
    p = 0
    for by in range(0, height, 8):
        for bx in range(bx_count):
            for y in range(8):
                row = by + y
                if row < height:
                    s = row * pitch + bx * 16
                    out[p:p + 16] = src[s:s + 16]
                p += 16
    return out


def encode_subimage(rgba: bytes, width: int, height: int,
                    fmt: int = pdw_mod.T8,
                    palette: np.ndarray | None = None) -> bytes:
    """One descriptor + swizzled texels + CLUT."""
    if width % 16 or height % 8:
        raise BuildError(
            f"{width}x{height}: the PSP swizzle block is 16 bytes by 8 rows, so "
            f"width must be a multiple of 16 and height a multiple of 8")
    px = np.frombuffer(rgba, np.uint8).reshape(-1, 4)
    if len(px) != width * height:
        raise BuildError(f"expected {width * height} pixels, got {len(px)}")

    ncol = 16 if fmt == pdw_mod.T4 else 256
    if palette is None:
        palette = _median_cut(px, ncol)
    if len(palette) > ncol:
        raise BuildError(f"palette has {len(palette)} entries, the format holds {ncol}")
    idx = _map_to_palette(px, palette)

    stride = width // 2 if fmt == pdw_mod.T4 else width
    phys = max(stride, 16)
    plane = bytearray(phys * height)
    if fmt == pdw_mod.T8:
        for y in range(height):
            plane[y * phys:y * phys + width] = idx[y * width:(y + 1) * width].tobytes()
    else:
        rows = idx.reshape(height, width)
        for y in range(height):
            lo = rows[y, 0::2] & 0x0F
            hi = (rows[y, 1::2] & 0x0F) << 4
            plane[y * phys:y * phys + stride] = (lo | hi).astype(np.uint8).tobytes()

    texels = swizzle(bytes(plane), phys, height)
    clut = bytearray(4 * ncol)
    clut[:4 * len(palette)] = palette.astype(np.uint8).tobytes()

    desc = struct.pack("<IHHBB6x", stride * height, width, height, fmt, 1)
    return desc + bytes(texels) + bytes(clut)


def build(images, fmt: int = pdw_mod.T8) -> bytes:
    """`images` is a list of (rgba bytes, width, height). Up to 12."""
    if not 1 <= len(images) <= 12:
        raise BuildError(f"a .PDW holds 1 to 12 sub-images, not {len(images)}")

    blobs = [encode_subimage(rgba, w, h, fmt) for rgba, w, h in images]
    offsets, cur = [], 64
    for b in blobs:
        offsets.append(cur)
        cur += len(b)

    out = bytearray(64)
    out[0:4] = b"PDW."
    struct.pack_into("<III", out, 4, cur, len(blobs), 0)
    for i, o in enumerate(offsets):
        struct.pack_into("<I", out, 16 + 4 * i, o)
    for b in blobs:
        out += b
    struct.pack_into("<I", out, 4, len(out))
    return bytes(out)


def from_png(path) -> tuple[bytes, int, int]:
    """Decode a PNG to (rgba, width, height) with no third-party dependency."""
    import zlib
    data = open(path, "rb").read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise BuildError(f"{path}: not a PNG")
    pos, idat, w = 8, bytearray(), None
    depth = colour = None
    palette = None
    trns = None
    while pos < len(data):
        ln = struct.unpack_from(">I", data, pos)[0]
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + ln]
        if tag == b"IHDR":
            w, h, depth, colour, comp, filt, interlace = struct.unpack(">IIBBBBB", body)
            if interlace:
                raise BuildError(f"{path}: interlaced PNGs are not supported")
            if depth != 8:
                raise BuildError(f"{path}: only 8 bits per channel, not {depth}")
        elif tag == b"PLTE":
            palette = np.frombuffer(body, np.uint8).reshape(-1, 3)
        elif tag == b"tRNS":
            trns = np.frombuffer(body, np.uint8)
        elif tag == b"IDAT":
            idat += body
        elif tag == b"IEND":
            break
        pos += 12 + ln

    nch = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[colour]
    raw = zlib.decompress(bytes(idat))
    stride = w * nch
    out = np.zeros((h, stride), np.uint8)
    prev = np.zeros(stride, np.uint8)
    p = 0
    for y in range(h):
        f = raw[p]
        line = np.frombuffer(raw, np.uint8, stride, p + 1).copy()
        p += 1 + stride
        if f == 1:
            for i in range(nch, stride):
                line[i] = (line[i] + line[i - nch]) & 0xFF
        elif f == 2:
            line = (line + prev) & 0xFF
        elif f == 3:
            for i in range(stride):
                a = line[i - nch] if i >= nch else 0
                line[i] = (line[i] + ((int(a) + int(prev[i])) >> 1)) & 0xFF
        elif f == 4:
            for i in range(stride):
                a = int(line[i - nch]) if i >= nch else 0
                b = int(prev[i])
                c = int(prev[i - nch]) if i >= nch else 0
                pp = a + b - c
                pa, pb, pc = abs(pp - a), abs(pp - b), abs(pp - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 0xFF
        out[y] = line
        prev = line

    px = out.reshape(h, w, nch)
    if colour == 6:
        rgba = px
    elif colour == 2:
        rgba = np.concatenate([px, np.full((h, w, 1), 255, np.uint8)], 2)
    elif colour == 0:
        rgba = np.concatenate([np.repeat(px, 3, 2),
                               np.full((h, w, 1), 255, np.uint8)], 2)
    elif colour == 4:
        rgba = np.concatenate([np.repeat(px[:, :, :1], 3, 2), px[:, :, 1:]], 2)
    else:                                     # indexed
        a = np.full((len(palette), 1), 255, np.uint8)
        if trns is not None:
            a[:len(trns), 0] = trns
        lut = np.concatenate([palette, a], 1)
        rgba = lut[px[:, :, 0]]
    return rgba.astype(np.uint8).tobytes(), w, h
