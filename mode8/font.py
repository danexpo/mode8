"""mode8.font: built-in crisp 5x7 pixel bitmap font (printable ASCII 32..126).

Fully self-contained and deterministic: no system fonts and no Pillow default font, so text renders
pixel-identically on every platform / Pillow version. Every glyph is a 7-row tuple of 5-bit masks
(bit 4 = leftmost column). Text is drawn with binary coverage only (zero anti-aliasing): every pixel
is either untouched or exactly the requested color.

Metrics (at ``scale=1``): glyph cell 5x7, horizontal advance 6 (1px letter spacing), line height 9.
"""
from __future__ import annotations

import json
import os
import re

import numpy as np
from PIL import Image

from .errors import InputError, validate_output_name
from .limits import MAX_SCALE
from . import __version__, _fsio

GLYPH_W = 5
GLYPH_H = 7
ADVANCE = 6
LINE_HEIGHT = 9
DEFAULT_COLOR: tuple[int, int, int] = (215, 225, 245)

# 7 rows of 5 columns each, '#' = ink. Kept as literal art so glyphs are easy to audit and tweak.
_GLYPH_ART: dict[str, str] = {
    " ": "..... ..... ..... ..... ..... ..... .....",
    "!": "..#.. ..#.. ..#.. ..#.. ..#.. ..... ..#..",
    '"': ".#.#. .#.#. .#.#. ..... ..... ..... .....",
    "#": ".#.#. .#.#. ##### .#.#. ##### .#.#. .#.#.",
    "$": "..#.. .#### #.#.. .###. ..#.# ####. ..#..",
    "%": "##... ##..# ...#. ..#.. .#... #..## ...##",
    "&": ".##.. #..#. #.#.. .#... #.#.# #..#. .##.#",
    "'": "..#.. ..#.. ..#.. ..... ..... ..... .....",
    "(": "...#. ..#.. .#... .#... .#... ..#.. ...#.",
    ")": ".#... ..#.. ...#. ...#. ...#. ..#.. .#...",
    "*": "..... ..#.. #.#.# .###. #.#.# ..#.. .....",
    "+": "..... ..#.. ..#.. ##### ..#.. ..#.. .....",
    ",": "..... ..... ..... ..... .##.. ..#.. .#...",
    "-": "..... ..... ..... ##### ..... ..... .....",
    ".": "..... ..... ..... ..... ..... .##.. .##..",
    "/": "..... ....# ...#. ..#.. .#... #.... .....",
    "0": ".###. #...# #..## #.#.# ##..# #...# .###.",
    "1": "..#.. .##.. ..#.. ..#.. ..#.. ..#.. .###.",
    "2": ".###. #...# ....# ...#. ..#.. .#... #####",
    "3": "##### ...#. ..#.. ...#. ....# #...# .###.",
    "4": "...#. ..##. .#.#. #..#. ##### ...#. ...#.",
    "5": "##### #.... ####. ....# ....# #...# .###.",
    "6": "..##. .#... #.... ####. #...# #...# .###.",
    "7": "##### ....# ...#. ..#.. .#... .#... .#...",
    "8": ".###. #...# #...# .###. #...# #...# .###.",
    "9": ".###. #...# #...# .#### ....# ...#. .##..",
    ":": "..... .##.. .##.. ..... .##.. .##.. .....",
    ";": "..... .##.. .##.. ..... .##.. ..#.. .#...",
    "<": "...#. ..#.. .#... #.... .#... ..#.. ...#.",
    "=": "..... ..... ##### ..... ##### ..... .....",
    ">": ".#... ..#.. ...#. ....# ...#. ..#.. .#...",
    "?": ".###. #...# ....# ...#. ..#.. ..... ..#..",
    "@": ".###. #...# ....# .##.# #.#.# #.#.# .###.",
    "A": ".###. #...# #...# ##### #...# #...# #...#",
    "B": "####. #...# #...# ####. #...# #...# ####.",
    "C": ".###. #...# #.... #.... #.... #...# .###.",
    "D": "###.. #..#. #...# #...# #...# #..#. ###..",
    "E": "##### #.... #.... ####. #.... #.... #####",
    "F": "##### #.... #.... ####. #.... #.... #....",
    "G": ".###. #...# #.... #.### #...# #...# .####",
    "H": "#...# #...# #...# ##### #...# #...# #...#",
    "I": ".###. ..#.. ..#.. ..#.. ..#.. ..#.. .###.",
    "J": "..### ...#. ...#. ...#. ...#. #..#. .##..",
    "K": "#...# #..#. #.#.. ##... #.#.. #..#. #...#",
    "L": "#.... #.... #.... #.... #.... #.... #####",
    "M": "#...# ##.## #.#.# #.#.# #...# #...# #...#",
    "N": "#...# #...# ##..# #.#.# #..## #...# #...#",
    "O": ".###. #...# #...# #...# #...# #...# .###.",
    "P": "####. #...# #...# ####. #.... #.... #....",
    "Q": ".###. #...# #...# #...# #.#.# #..#. .##.#",
    "R": "####. #...# #...# ####. #.#.. #..#. #...#",
    "S": ".#### #.... #.... .###. ....# ....# ####.",
    "T": "##### ..#.. ..#.. ..#.. ..#.. ..#.. ..#..",
    "U": "#...# #...# #...# #...# #...# #...# .###.",
    "V": "#...# #...# #...# #...# #...# .#.#. ..#..",
    "W": "#...# #...# #...# #.#.# #.#.# #.#.# .#.#.",
    "X": "#...# #...# .#.#. ..#.. .#.#. #...# #...#",
    "Y": "#...# #...# #...# .#.#. ..#.. ..#.. ..#..",
    "Z": "##### ....# ...#. ..#.. .#... #.... #####",
    "[": ".###. .#... .#... .#... .#... .#... .###.",
    "\\": "..... #.... .#... ..#.. ...#. ....# .....",
    "]": ".###. ...#. ...#. ...#. ...#. ...#. .###.",
    "^": "..#.. .#.#. #...# ..... ..... ..... .....",
    "_": "..... ..... ..... ..... ..... ..... #####",
    "`": ".#... ..#.. ...#. ..... ..... ..... .....",
    "a": "..... ..... .###. ....# .#### #...# .####",
    "b": "#.... #.... #.##. ##..# #...# #...# ####.",
    "c": "..... ..... .###. #.... #.... #...# .###.",
    "d": "....# ....# .##.# #..## #...# #...# .####",
    "e": "..... ..... .###. #...# ##### #.... .###.",
    "f": "..##. .#..# .#... ###.. .#... .#... .#...",
    "g": "..... .#### #...# #...# .#### ....# .###.",
    "h": "#.... #.... #.##. ##..# #...# #...# #...#",
    "i": "..#.. ..... .##.. ..#.. ..#.. ..#.. .###.",
    "j": "...#. ..... ..##. ...#. ...#. #..#. .##..",
    "k": "#.... #.... #..#. #.#.. ##... #.#.. #..#.",
    "l": ".##.. ..#.. ..#.. ..#.. ..#.. ..#.. .###.",
    "m": "..... ..... ##.#. #.#.# #.#.# #...# #...#",
    "n": "..... ..... #.##. ##..# #...# #...# #...#",
    "o": "..... ..... .###. #...# #...# #...# .###.",
    "p": "..... ..... ####. #...# ####. #.... #....",
    "q": "..... ..... .#### #...# .#### ....# ....#",
    "r": "..... ..... #.##. ##..# #.... #.... #....",
    "s": "..... ..... .#### #.... .###. ....# ####.",
    "t": ".#... .#... ###.. .#... .#... .#..# ..##.",
    "u": "..... ..... #...# #...# #...# #..## .##.#",
    "v": "..... ..... #...# #...# #...# .#.#. ..#..",
    "w": "..... ..... #...# #...# #.#.# #.#.# .#.#.",
    "x": "..... ..... #...# .#.#. ..#.. .#.#. #...#",
    "y": "..... ..... #...# #...# .#### ....# .###.",
    "z": "..... ..... ##### ...#. ..#.. .#... #####",
    "{": "...#. ..#.. ..#.. .#... ..#.. ..#.. ...#.",
    "|": "..#.. ..#.. ..#.. ..#.. ..#.. ..#.. ..#..",
    "}": ".#... ..#.. ..#.. ...#. ..#.. ..#.. .#...",
    "~": "..... ..... .#... #.#.# ...#. ..... .....",
}


def _parse(art: str) -> tuple[int, ...]:
    rows = art.split()
    if len(rows) != GLYPH_H or any(len(r) != GLYPH_W for r in rows):
        raise InputError(f"bad glyph art {art!r}")
    return tuple(int(r.replace("#", "1").replace(".", "0"), 2) for r in rows)


GLYPHS: dict[str, tuple[int, ...]] = {ch: _parse(art) for ch, art in _GLYPH_ART.items()}
FALLBACK = "?"

_BITS = np.array([1 << (GLYPH_W - 1 - i) for i in range(GLYPH_W)], dtype=np.int64)
_GLYPH_MASKS: dict[str, np.ndarray] = {
    ch: (np.array(rows, dtype=np.int64)[:, None] & _BITS[None, :]) != 0 for ch, rows in GLYPHS.items()
}


def _check_scale(scale: int) -> int:
    if isinstance(scale, bool) or int(scale) != scale or int(scale) < 1:
        raise InputError(f"scale must be an integer >= 1, got {scale!r}")
    return int(scale)


def _norm_line(line: str) -> str:
    return "".join(ch if ch in GLYPHS else (" " if ch == "\t" else FALLBACK) for ch in line)


def _lines(text: str) -> list[str]:
    return [_norm_line(ln) for ln in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")]


def line_width(line: str, scale: int = 1) -> int:
    """Pixel width of a single line (no newline handling)."""
    s = _check_scale(scale)
    return len(line) * ADVANCE * s - s if line else 0


def text_width(text: str, scale: int = 1) -> int:
    """Exact pixel width of `text` (max line width for multi-line text, 0 for empty text)."""
    s = _check_scale(scale)
    if not text:
        return 0
    return max(line_width(ln, s) for ln in _lines(text))


def text_height(text: str, scale: int = 1) -> int:
    """Exact pixel height of `text`: the glyph height plus one line height per extra line (0 if empty)."""
    s = _check_scale(scale)
    if not text:
        return 0
    return ((len(_lines(text)) - 1) * LINE_HEIGHT + GLYPH_H) * s


def text_mask(text: str, scale: int = 1) -> np.ndarray:
    """Boolean ink mask (H, W) of `text` at integer `scale`."""
    s = _check_scale(scale)
    lines = _lines(text) if text else []
    w1 = max((line_width(ln) for ln in lines), default=0)
    h1 = (len(lines) - 1) * LINE_HEIGHT + GLYPH_H if lines else 0
    mask = np.zeros((h1, w1), dtype=bool)
    for li, ln in enumerate(lines):
        y = li * LINE_HEIGHT
        for ci, ch in enumerate(ln):
            x = ci * ADVANCE
            mask[y:y + GLYPH_H, x:x + GLYPH_W] |= _GLYPH_MASKS[ch]
    if s > 1:
        mask = np.repeat(np.repeat(mask, s, axis=0), s, axis=1)
    return mask


def _rgb(color) -> tuple[int, int, int]:
    c = tuple(int(v) for v in color)
    if len(c) < 3 or any(not 0 <= v <= 255 for v in c[:3]):
        raise InputError(f"color must be an (r, g, b) tuple of 0..255 ints, got {color!r}")
    return c[0], c[1], c[2]


def render_text(text: str, color: tuple[int, int, int] = DEFAULT_COLOR, scale: int = 1) -> Image.Image:
    """Render `text` (``\\n`` = new line) as an RGBA image with binary alpha and a single ink color."""
    rgb = _rgb(color)
    mask = text_mask(text, scale)
    arr = np.zeros(mask.shape + (4,), dtype=np.uint8)
    arr[mask] = (*rgb, 255)
    return Image.fromarray(arr, "RGBA")


def draw_text(
    im: Image.Image,
    xy: tuple[int, int],
    text: str,
    color: tuple[int, int, int] = DEFAULT_COLOR,
    scale: int = 1,
) -> None:
    """Blit crisp pixel glyphs onto `im` in place with top-left at `xy`, clipped to the image bounds.

    Ink pixels are set to exactly `color` (alpha 255 on RGBA/LA images); every other pixel is untouched.
    """
    rgb = _rgb(color)
    mask = text_mask(text, scale)
    if not mask.size:
        return
    x0, y0 = int(xy[0]), int(xy[1])
    mh, mw = mask.shape
    cx0, cy0 = max(0, -x0), max(0, -y0)
    cx1, cy1 = min(mw, im.width - x0), min(mh, im.height - y0)
    if cx1 <= cx0 or cy1 <= cy0:
        return
    sub = mask[cy0:cy1, cx0:cx1]
    if im.mode == "RGBA":
        fill: tuple | int = (*rgb, 255)
    elif im.mode == "RGB":
        fill = rgb
    elif im.mode in ("L", "LA"):
        lum = (rgb[0] * 299 + rgb[1] * 587 + rgb[2] * 114 + 500) // 1000
        fill = (lum, 255) if im.mode == "LA" else lum
    else:
        raise InputError(f"draw_text supports RGB/RGBA/L/LA images, got mode {im.mode!r}")
    stamp = Image.fromarray(sub.astype(np.uint8) * 255, "L")
    im.paste(fill, (x0 + cx0, y0 + cy0, x0 + cx1, y0 + cy1), stamp)


# ---------------------------------------------------------------------------
# Bitmap font export (AngelCode BMFont text `.fnt` + atlas `.png` + `.json`)
# ---------------------------------------------------------------------------

FONT_EXPORT_FORMATS = ("png", "fnt", "json")
# `<name>_font.json` (`"format": "mode8-bitmap-font"`) layout version; `mode8_version` records the app.
FONT_MANIFEST_VERSION = 1
FONT_FIRST_CHAR = 32
FONT_LAST_CHAR = 126
FONT_ATLAS_COLUMNS = 16
FONT_ATLAS_PADDING = 1
MAX_EXPORT_SCALE = MAX_SCALE  # mode8.limits

_HEX_RE = re.compile(r"#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})")
_FONT_NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")


def _parse_color(value, label: str) -> tuple[int, int, int]:
    """`'#rrggbb'` / `'#rgb'` (leading `#` optional) or an `(r, g, b)` tuple -> validated RGB tuple."""
    if isinstance(value, str):
        m = _HEX_RE.fullmatch(value.strip())
        if not m:
            raise InputError(f"{label} must be a '#rrggbb' hex string or an (r, g, b) tuple, got {value!r}")
        h = m.group(1)
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    try:
        items = list(value)
    except TypeError:
        raise InputError(f"{label} must be a '#rrggbb' hex string or an (r, g, b) tuple, got {value!r}") from None
    if len(items) not in (3, 4) or any(isinstance(v, (bool, float)) or not isinstance(v, (int, np.integer))
                                       for v in items):
        raise InputError(f"{label} must be an (r, g, b) tuple of 0..255 ints, got {value!r}")
    rgb = tuple(int(v) for v in items[:3])
    if any(not 0 <= v <= 255 for v in rgb):
        raise InputError(f"{label} must be an (r, g, b) tuple of 0..255 ints, got {value!r}")
    return rgb[0], rgb[1], rgb[2]


def _hex_color(rgb: tuple[int, int, int] | None) -> str | None:
    return None if rgb is None else "#%02x%02x%02x" % rgb


def _font_layout(scale: int, outline: bool, shadow: bool) -> dict:
    """Cell geometry (scaled px). Effects grow the cell so they are never clipped; the ink sits at (ext_l, ext_t)."""
    ext_l = ext_t = 1 if outline else 0
    ext_r = ext_b = (1 if outline else 0) + (1 if shadow else 0)
    s = scale
    cell_w = (GLYPH_W + ext_l + ext_r) * s
    cell_h = (GLYPH_H + ext_t + ext_b) * s
    count = FONT_LAST_CHAR - FONT_FIRST_CHAR + 1
    cols = min(FONT_ATLAS_COLUMNS, count)
    rows = -(-count // cols)
    pad = FONT_ATLAS_PADDING
    return {
        "ext_l": ext_l * s, "ext_t": ext_t * s, "ext_r": ext_r * s, "ext_b": ext_b * s,
        "cell_w": cell_w, "cell_h": cell_h, "cols": cols, "rows": rows, "pad": pad,
        "atlas_w": cols * (cell_w + pad) + pad, "atlas_h": rows * (cell_h + pad) + pad,
        # Cells never overlap on screen: the advance keeps the font's 1px (scaled) letter gap after the effects.
        "xadvance": (ADVANCE + ext_l + ext_r) * s,
        "base": (ext_t + GLYPH_H) * s,
        "line_height": max(LINE_HEIGHT * s, cell_h),
    }


def _dilate8(mask: np.ndarray) -> np.ndarray:
    out = mask.copy()
    h, w = mask.shape
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx == 0 and dy == 0:
                continue
            ys, yd = (slice(0, h - dy), slice(dy, h)) if dy >= 0 else (slice(-dy, h), slice(0, h + dy))
            xs, xd = (slice(0, w - dx), slice(dx, w)) if dx >= 0 else (slice(-dx, w), slice(0, w + dx))
            out[yd, xd] |= mask[ys, xs]
    return out


def _glyph_cell(ch: str, rgb, outline_rgb, shadow_rgb, scale: int) -> np.ndarray:
    """RGBA cell for one glyph: foreground > 8-connected 1px outline > (+1, +1) drop shadow, all scaled by `scale`."""
    lay = _font_layout(1, outline_rgb is not None, shadow_rgb is not None)
    h1, w1 = lay["cell_h"], lay["cell_w"]
    fg = np.zeros((h1, w1), dtype=bool)
    fg[lay["ext_t"]:lay["ext_t"] + GLYPH_H, lay["ext_l"]:lay["ext_l"] + GLYPH_W] = _GLYPH_MASKS[ch]
    ol = (_dilate8(fg) & ~fg) if outline_rgb is not None else np.zeros_like(fg)
    body = fg | ol
    sh = np.zeros_like(fg)
    if shadow_rgb is not None:
        sh[1:, 1:] = body[:-1, :-1]
        sh &= ~body
    arr = np.zeros((h1, w1, 4), dtype=np.uint8)
    if shadow_rgb is not None:
        arr[sh] = (*shadow_rgb, 255)
    if outline_rgb is not None:
        arr[ol] = (*outline_rgb, 255)
    arr[fg] = (*rgb, 255)
    if scale > 1:
        arr = np.repeat(np.repeat(arr, scale, axis=0), scale, axis=1)
    return arr


def _fnt_text(name: str, image: str, lay: dict, chars: list[dict], scale: int) -> str:
    lines = [
        f'info face="{name}" size={GLYPH_H * scale} bold=0 italic=0 charset="" unicode=1 stretchH=100 '
        f'smooth=0 aa=1 padding=0,0,0,0 spacing={lay["pad"]},{lay["pad"]} outline=0',
        f'common lineHeight={lay["line_height"]} base={lay["base"]} scaleW={lay["atlas_w"]} '
        f'scaleH={lay["atlas_h"]} pages=1 packed=0 alphaChnl=0 redChnl=0 greenChnl=0 blueChnl=0',
        f'page id=0 file="{image}"',
        f"chars count={len(chars)}",
    ]
    for c in chars:
        lines.append(
            f'char id={c["code"]} x={c["x"]} y={c["y"]} width={c["width"]} height={c["height"]} '
            f'xoffset={c["xoffset"]} yoffset={c["yoffset"]} xadvance={c["xadvance"]} page=0 chnl=15'
        )
    return "\n".join(lines) + "\n"


def export_font(
    out_dir: str,
    name: str = "font",
    color: tuple[int, int, int] | str = (255, 255, 255),
    outline: tuple[int, int, int] | str | None = None,
    shadow: tuple[int, int, int] | str | None = None,
    scale: int = 1,
    formats: tuple[str, ...] | list[str] = ("png", "fnt", "json"),
) -> dict:
    """Export the built-in 5x7 pixel font as an AngelCode BMFont text `.fnt` + atlas `.png` + `.json`.

    - `color` / `outline` / `shadow` accept `'#rrggbb'` hex strings or `(r, g, b)` tuples.
    - `scale` is an integer 1..16; every effect is 1px * `scale` thick.
    - `outline` adds an 8-connected outline around the ink (never overwriting it); `shadow` adds a drop shadow at
      (+scale, +scale) behind the ink and the outline. Cells grow so effects are never clipped.
    - All 95 printable ASCII glyphs (32..126, including the blank space cell) are packed row-major into a
      16-column grid with 1px transparent padding around every cell, so texture sampling never bleeds.
    - Pixels are binary alpha (0 / 255) and only ever transparent or one of color / outline / shadow.
    - Glyph rects use `xoffset=0 yoffset=0`; `base` is the ink bottom inside the cell and `xadvance` keeps the
      font's 1px (scaled) letter gap after the effects.

    Writes `<name>.png` (when "png" or "fnt" is requested; the `.fnt` page references it), `<name>.fnt` and
    `<name>_font.json` (the metrics; `_font` keeps it from colliding with a `mode8 ui` kit's
    `<name>_ui.json` in a shared folder). Everything is validated before any file is written. Output is
    byte-deterministic.
    """
    validate_output_name(name, "font name")
    if isinstance(scale, bool) or not isinstance(scale, (int, np.integer)) or not 1 <= int(scale) <= MAX_EXPORT_SCALE:
        raise InputError(f"scale must be an integer in 1..{MAX_EXPORT_SCALE}, got {scale!r}", param="scale")
    scale = int(scale)
    if isinstance(formats, str) or not isinstance(formats, (tuple, list)):
        raise InputError(f"formats must be a list/tuple drawn from {FONT_EXPORT_FORMATS}, got {formats!r}")
    if not formats:
        raise InputError("formats must not be empty")
    for f in formats:
        if f not in FONT_EXPORT_FORMATS:
            raise InputError(f"unknown font export format {f!r} (expected one of {FONT_EXPORT_FORMATS})")
    if not isinstance(out_dir, (str, os.PathLike)) or not str(out_dir):
        raise InputError("out_dir must be a non-empty path")
    rgb = _parse_color(color, "color")
    outline_rgb = None if outline is None else _parse_color(outline, "outline")
    shadow_rgb = None if shadow is None else _parse_color(shadow, "shadow")

    lay = _font_layout(scale, outline_rgb is not None, shadow_rgb is not None)
    pad, cw, chh = lay["pad"], lay["cell_w"], lay["cell_h"]
    atlas = np.zeros((lay["atlas_h"], lay["atlas_w"], 4), dtype=np.uint8)
    chars: list[dict] = []
    for i, code in enumerate(range(FONT_FIRST_CHAR, FONT_LAST_CHAR + 1)):
        ch = chr(code)
        x = pad + (i % lay["cols"]) * (cw + pad)
        y = pad + (i // lay["cols"]) * (chh + pad)
        atlas[y:y + chh, x:x + cw] = _glyph_cell(ch, rgb, outline_rgb, shadow_rgb, scale)
        chars.append({"code": code, "char": ch, "x": x, "y": y, "width": cw, "height": chh,
                      "xoffset": 0, "yoffset": 0, "xadvance": lay["xadvance"]})

    out_dir = os.fspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    image_name = f"{name}.png"
    result: dict = {"name": name, "out_dir": out_dir, "files": [], "png": None, "fnt": None, "json": None,
                    "glyph_count": len(chars), "atlas_size": [lay["atlas_w"], lay["atlas_h"]], "scale": scale,
                    "line_height": lay["line_height"]}
    if "png" in formats or "fnt" in formats:
        path = os.path.join(out_dir, image_name)
        _fsio.save_image(path, Image.fromarray(atlas, "RGBA"), format="PNG")
        result["png"] = path
        result["files"].append(path)
    if "fnt" in formats:
        path = os.path.join(out_dir, f"{name}.fnt")
        _fsio.write_text(path, _fnt_text(name, image_name, lay, chars, scale))
        result["fnt"] = path
        result["files"].append(path)
    if "json" in formats:
        meta = {
            "format": "mode8-bitmap-font",
            "format_version": FONT_MANIFEST_VERSION,
            "mode8_version": __version__,
            "name": name,
            "image": image_name,
            "scale": scale,
            "glyph_w": GLYPH_W * scale,
            "glyph_h": GLYPH_H * scale,
            "cell_w": cw,
            "cell_h": chh,
            "advance": lay["xadvance"],
            "line_height": lay["line_height"],
            "base": lay["base"],
            "padding": pad,
            "atlas_size": [lay["atlas_w"], lay["atlas_h"]],
            "ink_offset": [lay["ext_l"], lay["ext_t"]],
            "color": _hex_color(rgb),
            "outline": _hex_color(outline_rgb),
            "shadow": _hex_color(shadow_rgb),
            "glyph_count": len(chars),
            "chars": chars,
        }
        path = os.path.join(out_dir, f"{name}_font.json")
        _fsio.write_text(path, json.dumps(meta, indent=2, ensure_ascii=True) + "\n")
        result["json"] = path
        result["files"].append(path)
    return result


__all__ = [
    "ADVANCE",
    "DEFAULT_COLOR",
    "FONT_EXPORT_FORMATS",
    "GLYPHS",
    "GLYPH_H",
    "GLYPH_W",
    "LINE_HEIGHT",
    "draw_text",
    "export_font",
    "line_width",
    "render_text",
    "text_height",
    "text_mask",
    "text_width",
]
