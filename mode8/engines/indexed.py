"""Indexed-color engine writer: a palettized PNG plus a hex palette file.

Writes two files into `ctx.out_dir`:

* `<name>_indexed.png` - a mode ``P`` PNG of the atlas whose index 0 is reserved for transparency
  (``(0, 0, 0)`` with ``tRNS`` index 0) and whose remaining entries are the opaque palette;
* `<name>.hex` - the opaque palette as lowercase ``rrggbb`` lines (no ``#``), in index order
  starting at index 1, so it loads in common pixel-art editors as a palette file.

Palette order is the project palette (`ctx.palette`) exactly as given. Opaque pure black is
Mode 8's standard outline colour, so when the atlas uses it and the palette lacks it, it is
appended as one extra opaque entry; pass ``options={"allow_outline_black": False}`` to reject it
instead. Without a project palette the opaque colours actually present in the atlas are used,
sorted by RGB. The atlas must be strictly indexed-safe: any semi-transparent pixel, or any opaque
colour outside the palette, raises `ValueError` naming the offending colours, so reopening the PNG
and converting to RGBA reproduces the atlas pixel-for-pixel (fully transparent pixels become
``(0, 0, 0, 0)``).
"""
from __future__ import annotations

import os

import numpy as np
from PIL import Image

from ..errors import InputError
from .. import _fsio
from . import ExportContext

TRANSPARENT_INDEX = 0
MAX_COLORS = 256
OUTLINE_BLACK = (0, 0, 0)
_MAX_REPORTED = 8


def _hex(rgb) -> str:
    return "{:02x}{:02x}{:02x}".format(*rgb)


def _colors_msg(colors: list[tuple[int, ...]]) -> str:
    shown = ", ".join(f"#{_hex(c[:3])}" + (f" (alpha {c[3]})" if len(c) > 3 else "") for c in colors[:_MAX_REPORTED])
    more = len(colors) - _MAX_REPORTED
    return shown + (f" and {more} more" if more > 0 else "")


def _unique_rgb(keys: np.ndarray) -> list[tuple[int, int, int]]:
    return [((int(k) >> 16) & 255, (int(k) >> 8) & 255, int(k) & 255) for k in np.unique(keys)]


def build_palette(ctx: ExportContext) -> tuple[list[tuple[int, int, int]], np.ndarray]:
    """Return `(opaque_palette, index_array)` for `ctx.atlas`, validating it is indexed-safe.

    `opaque_palette` is the ordered list of RGB entries at indices 1..N; `index_array` is the
    ``uint8`` (H, W) array of palette indices with 0 for transparent pixels.
    """
    rgba = np.asarray(ctx.atlas.convert("RGBA"), dtype=np.uint8)
    alpha = rgba[..., 3]
    semi = (alpha > 0) & (alpha < 255)
    if semi.any():
        found = sorted({tuple(int(v) for v in px) for px in rgba[semi]})
        raise InputError(
            f"indexed export needs fully opaque or fully transparent pixels; "
            f"{int(semi.sum())} semi-transparent pixel(s) found: {_colors_msg(found)}",
            param="inputs",
        )
    opaque = alpha == 255
    keys = (rgba[..., 0].astype(np.int64) << 16) | (rgba[..., 1].astype(np.int64) << 8) | rgba[..., 2].astype(np.int64)
    used = _unique_rgb(keys[opaque])

    if ctx.palette is not None:
        palette = list(dict.fromkeys((int(c[0]), int(c[1]), int(c[2])) for c in ctx.palette))
        allowed = set(palette)
        if OUTLINE_BLACK in used and OUTLINE_BLACK not in allowed and ctx.options.get("allow_outline_black", True):
            palette.append(OUTLINE_BLACK)
            allowed.add(OUTLINE_BLACK)
        off = [c for c in used if c not in allowed]
        if off:
            raise InputError(f"indexed export found {len(off)} off-palette color(s): {_colors_msg(off)}",
                             param="palette")
    else:
        palette = used
    if len(palette) > MAX_COLORS - 1:
        raise InputError(
            f"indexed export supports at most {MAX_COLORS - 1} opaque colors "
            f"(index 0 is transparent); got {len(palette)}",
            param="palette",
        )

    index = np.zeros(alpha.shape, dtype=np.uint8)
    lut = {(r << 16) | (g << 8) | b: i for i, (r, g, b) in enumerate(palette, start=1)}
    if opaque.any():
        okeys = keys[opaque]
        uniq, inverse = np.unique(okeys, return_inverse=True)
        mapped = np.array([lut[int(k)] for k in uniq], dtype=np.uint8)
        index[opaque] = mapped[inverse.reshape(-1)]
    return palette, index


def validate(ctx: ExportContext) -> None:
    """Raise `ValueError` when the atlas is not indexed-safe for `ctx.palette` (writes nothing)."""
    build_palette(ctx)


def write(ctx: ExportContext) -> dict:
    """Write `<name>_indexed.png` and `<name>.hex` into `ctx.out_dir` and return their report."""
    palette, index = build_palette(ctx)
    im = Image.frombytes("P", (index.shape[1], index.shape[0]), index.tobytes())
    flat = [0, 0, 0]
    for rgb in palette:
        flat.extend(rgb)
    im.putpalette(flat, "RGB")

    png_path = os.path.join(ctx.out_dir, f"{ctx.name}_indexed.png")
    hex_path = os.path.join(ctx.out_dir, f"{ctx.name}.hex")
    _fsio.save_image(png_path, im, format="PNG", transparency=TRANSPARENT_INDEX)
    _fsio.write_text(hex_path, "".join(f"{_hex(c)}\n" for c in palette), encoding="ascii")
    return {
        "png": png_path,
        "hex": hex_path,
        "files": [png_path, hex_path],
        "colors": len(palette),
        "transparent_index": TRANSPARENT_INDEX,
    }


__all__ = ["build_palette", "validate", "write"]
