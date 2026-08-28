"""`.PDW` textures -- swizzled 4/8-bit CLUT images with a per-sub-image palette.

`docs/formats/PDW.md` is the reference. Two things in it are not optional and
both are one-line mistakes that produce garbage rather than an error:

  * texels occupy `max(stride, 16) * height` bytes, not the declared size. The
    PSP swizzle block is 16 bytes wide, so an 8-pixel-wide image is padded to
    16 and the palette does not start where the size field says. 182 files.
  * each sub-image carries its own palette, immediately after its own texels.
    Reading the last one and using it throughout gets 321 files wrong.

A sub-image is not a mip level, whatever `PDW_GetMipDesc` calls its argument.
`SEA00A0.PDW` holds eight images of unrelated sizes.
"""

from __future__ import annotations

import struct

T4 = 0
T8 = 1


class SubImage:
    __slots__ = ("index", "width", "height", "fmt", "swizzled",
                 "_texels", "_clut", "_rgba")

    def __init__(self, index, width, height, fmt, swizzled, texels, clut):
        self.index = index
        self.width = width
        self.height = height
        self.fmt = fmt
        self.swizzled = swizzled
        self._texels = texels
        self._clut = clut
        self._rgba = None

    @property
    def palette(self) -> list[tuple[int, int, int, int]]:
        n = len(self._clut) // 4
        return [tuple(self._clut[4 * i:4 * i + 4]) for i in range(n)]

    def indices(self) -> bytearray:
        """Unswizzled palette indices, one byte per pixel, row-major."""
        w, h = self.width, self.height
        stride = w // 2 if self.fmt == T4 else w
        phys = max(stride, 16)
        src = unswizzle(self._texels, phys, h) if self.swizzled else self._texels

        out = bytearray(w * h)
        if self.fmt == T8:
            for y in range(h):
                out[y * w:(y + 1) * w] = src[y * phys:y * phys + w]
        else:
            for y in range(h):
                row = src[y * phys: y * phys + stride]
                o = y * w
                for x, byte in enumerate(row):
                    # PSP T4 is low nibble first.
                    out[o + 2 * x] = byte & 0x0F
                    if o + 2 * x + 1 < len(out):
                        out[o + 2 * x + 1] = byte >> 4
        return out

    def rgba(self) -> bytearray:
        """w*h*4 bytes, RGBA8888. Alpha is passed through unchanged."""
        if self._rgba is None:
            idx = self.indices()
            clut = self._clut
            n = len(clut) // 4
            out = bytearray(len(idx) * 4)
            for i, v in enumerate(idx):
                if v < n:
                    out[4 * i:4 * i + 4] = clut[4 * v:4 * v + 4]
            self._rgba = out
        return self._rgba

    def __repr__(self):
        return (f"<SubImage {self.index} {self.width}x{self.height} "
                f"{'T4' if self.fmt == T4 else 'T8'}>")


class Pdw:
    def __init__(self, name: str, images: list[SubImage], declared: int):
        self.name = name
        self.images = images
        self.declared_size = declared

    def __len__(self):
        return len(self.images)

    def __getitem__(self, i):
        return self.images[i]

    def __repr__(self):
        return f"<Pdw {self.name} {len(self.images)} images>"


def unswizzle(src: bytes, pitch: int, height: int) -> bytearray:
    """PSP GE block interleave: 16-byte wide, 8-row tall blocks in raster order."""
    out = bytearray(pitch * height)
    bx_count = pitch // 16
    p = 0
    for by in range(0, height, 8):
        for bx in range(bx_count):
            for y in range(8):
                row = by + y
                if row >= height:
                    p += 16
                    continue
                d = row * pitch + bx * 16
                out[d:d + 16] = src[p:p + 16]
                p += 16
    return out


def parse(data: bytes, name: str = "") -> Pdw:
    if len(data) < 64 or data[:4] != b"PDW.":
        raise ValueError(f"{name or 'blob'}: not a PDW ({data[:4]!r})")
    total, count, zero = struct.unpack_from("<III", data, 4)
    offs = struct.unpack_from("<12I", data, 16)[:count]

    images = []
    for i, o in enumerate(offs):
        size, w, h, fmt, swz = struct.unpack_from("<IHHBB", data, o)
        if fmt not in (T4, T8):
            raise ValueError(f"{name}: sub-image {i} has pixel format {fmt}")
        stride = w // 2 if fmt == T4 else w
        phys = max(stride, 16) * h
        texels = data[o + 16: o + 16 + phys]
        ncol = 16 if fmt == T4 else 256
        clut = data[o + 16 + phys: o + 16 + phys + 4 * ncol]
        if len(texels) < phys or len(clut) < 4 * ncol:
            raise ValueError(f"{name}: sub-image {i} runs past the end of the record")
        images.append(SubImage(i, w, h, fmt, bool(swz), texels, clut))
    return Pdw(name, images, total)


# -- PNG output, without a third-party dependency --------------------------

def write_png(path, width: int, height: int, rgba: bytes) -> None:
    import zlib as _zlib
    raw = bytearray()
    for y in range(height):
        raw.append(0)                                   # filter: none
        raw += rgba[y * width * 4:(y + 1) * width * 4]

    def chunk(tag: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + tag + body
                + struct.pack(">I", _zlib.crc32(tag + body) & 0xFFFFFFFF))

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)))
        f.write(chunk(b"IDAT", _zlib.compress(bytes(raw), 6)))
        f.write(chunk(b"IEND", b""))


def png_bytes(sub: SubImage) -> bytes:
    """The same PNG, in memory -- what the glTF writer embeds."""
    import io
    import zlib as _zlib
    rgba = sub.rgba()
    raw = bytearray()
    w, h = sub.width, sub.height
    for y in range(h):
        raw.append(0)
        raw += rgba[y * w * 4:(y + 1) * w * 4]

    def chunk(tag: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + tag + body
                + struct.pack(">I", _zlib.crc32(tag + body) & 0xFFFFFFFF))

    buf = io.BytesIO()
    buf.write(b"\x89PNG\r\n\x1a\n")
    buf.write(chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)))
    buf.write(chunk(b"IDAT", _zlib.compress(bytes(raw), 6)))
    buf.write(chunk(b"IEND", b""))
    return buf.getvalue()
