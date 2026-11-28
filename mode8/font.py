"""mode8.font: built-in crisp 5x7 pixel bitmap font (printable ASCII 32..126).

Fully self-contained and deterministic: no system fonts and no Pillow default font, so text renders
pixel-identically on every platform / Pillow version. Every glyph is a 7-row tuple of 5-bit masks
(bit 4 = leftmost column). Text is drawn with binary coverage only (zero anti-aliasing): every pixel
is either untouched or exactly the requested color.

Metrics (at ``scale=1``): glyph cell 5x7, horizontal advance 6 (1px letter spacing), line height 9.
"""
from __future__ import annotations

import numpy as np
from PIL import Image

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
        raise ValueError(f"bad glyph art {art!r}")
    return tuple(int(r.replace("#", "1").replace(".", "0"), 2) for r in rows)


GLYPHS: dict[str, tuple[int, ...]] = {ch: _parse(art) for ch, art in _GLYPH_ART.items()}
FALLBACK = "?"

_BITS = np.array([1 << (GLYPH_W - 1 - i) for i in range(GLYPH_W)], dtype=np.int64)
_GLYPH_MASKS: dict[str, np.ndarray] = {
    ch: (np.array(rows, dtype=np.int64)[:, None] & _BITS[None, :]) != 0 for ch, rows in GLYPHS.items()
}


def _check_scale(scale: int) -> int:
    if isinstance(scale, bool) or int(scale) != scale or int(scale) < 1:
        raise ValueError(f"scale must be an integer >= 1, got {scale!r}")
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
        raise ValueError(f"color must be an (r, g, b) tuple of 0..255 ints, got {color!r}")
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
        raise ValueError(f"draw_text supports RGB/RGBA/L/LA images, got mode {im.mode!r}")
    stamp = Image.fromarray(sub.astype(np.uint8) * 255, "L")
    im.paste(fill, (x0 + cx0, y0 + cy0, x0 + cx1, y0 + cy1), stamp)


__all__ = [
    "ADVANCE",
    "DEFAULT_COLOR",
    "GLYPHS",
    "GLYPH_H",
    "GLYPH_W",
    "LINE_HEIGHT",
    "draw_text",
    "line_width",
    "render_text",
    "text_height",
    "text_mask",
    "text_width",
]
