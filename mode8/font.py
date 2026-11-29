"""mode8.font: built-in crisp pixel bitmap font (printable ASCII 32..126), proportional by default.

Fully self-contained and deterministic: no system fonts and no Pillow default font, so text renders
pixel-identically on every platform / Pillow version. Every glyph is drawn on a 5x9 cell: a 7 px cap
height above the baseline plus a 2 px descender below it, so `g`, `j`, `p`, `q` and `y` hang below the
line instead of being squeezed into it. Text is drawn with binary coverage only (zero anti-aliasing):
every pixel is either untouched or exactly the requested color.

Spacing (at ``scale=1``):

* proportional (the default): each glyph advances by its own ink width plus a 1 px letter gap; the
  digits stay tabular (all 5 px wide) so counters do not jitter; a space advances 3 px.
* ``mono=True``: every glyph advances 6 px (5 px cell + 1 px gap), with serifed `i` and `l`.

Line height is 11 px: 2 px of leading above the caps, 7 px caps, 2 px descender, so the caps sit in the
middle of the line box (what Godot uses to center text in a button).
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

GLYPH_W = 5        # widest glyph / the monospace cell width
GLYPH_H = 9        # cell height: cap height + descender
CAP_HEIGHT = 7     # rows above the baseline (the ascent of the ink)
DESCENT = 2        # rows below the baseline
ADVANCE = 6        # monospace advance, and the largest proportional advance
LINE_HEIGHT = 11   # baseline-to-baseline distance
LEADING = LINE_HEIGHT - GLYPH_H   # empty rows above the caps in a line box (BMFont `yoffset`)
SPACE_WIDTH = 2    # a space is 2 px plus the letter gap: words sit 4 px apart
DEFAULT_COLOR: tuple[int, int, int] = (215, 225, 245)

# 9 rows of 5 columns each, '#' = ink. Rows 0-6 are the cap height (row 6 sits on the baseline), rows
# 7-8 the descender; lowercase x-height is rows 2-6. Narrow glyphs are centered in the 5-column cell so
# the monospace layout stays balanced; proportional spacing trims the empty columns. Kept as literal art
# so glyphs are easy to audit and tweak.
_GLYPH_ART: dict[str, str] = {
    " ": "..... ..... ..... ..... ..... ..... ..... ..... .....",
    "!": "..#.. ..#.. ..#.. ..#.. ..#.. ..... ..#.. ..... .....",
    '"': ".#.#. .#.#. ..... ..... ..... ..... ..... ..... .....",
    "#": ".#.#. .#.#. ##### .#.#. ##### .#.#. .#.#. ..... .....",
    "$": "..#.. .#### #.#.. .###. ..#.# ####. ..#.. ..... .....",
    "%": "##... ##..# ...#. ..#.. .#... #..## ...## ..... .....",
    "&": ".##.. #..#. #.#.. .#... #.#.# #..#. .##.# ..... .....",
    "'": "..#.. ..#.. ..... ..... ..... ..... ..... ..... .....",
    "(": "...#. ..#.. ..#.. ..#.. ..#.. ..#.. ..#.. ..#.. ...#.",
    ")": ".#... ..#.. ..#.. ..#.. ..#.. ..#.. ..#.. ..#.. .#...",
    "*": "..... ..#.. #.#.# .###. #.#.# ..#.. ..... ..... .....",
    "+": "..... ..#.. ..#.. ##### ..#.. ..#.. ..... ..... .....",
    ",": "..... ..... ..... ..... ..... ..... ..#.. .#... .....",
    "-": "..... ..... ..... .###. ..... ..... ..... ..... .....",
    ".": "..... ..... ..... ..... ..... ..... ..#.. ..... .....",
    "/": "..... ....# ...#. ..#.. .#... #.... ..... ..... .....",
    "0": ".###. #...# #..## #.#.# ##..# #...# .###. ..... .....",
    "1": "..#.. .##.. ..#.. ..#.. ..#.. ..#.. .###. ..... .....",
    "2": ".###. #...# ....# ...#. ..#.. .#... ##### ..... .....",
    "3": "##### ...#. ..#.. ...#. ....# #...# .###. ..... .....",
    "4": "...#. ..##. .#.#. #..#. ##### ...#. ...#. ..... .....",
    "5": "##### #.... ####. ....# ....# #...# .###. ..... .....",
    "6": "..##. .#... #.... ####. #...# #...# .###. ..... .....",
    "7": "##### ....# ...#. ..#.. .#... .#... .#... ..... .....",
    "8": ".###. #...# #...# .###. #...# #...# .###. ..... .....",
    "9": ".###. #...# #...# .#### ....# ...#. .##.. ..... .....",
    ":": "..... ..... ..... ..#.. ..... ..... ..#.. ..... .....",
    ";": "..... ..... ..... ..#.. ..... ..... ..#.. .#... .....",
    "<": "..... ...#. ..#.. .#... ..#.. ...#. ..... ..... .....",
    "=": "..... ..... ##### ..... ##### ..... ..... ..... .....",
    ">": "..... .#... ..#.. ...#. ..#.. .#... ..... ..... .....",
    "?": ".###. #...# ....# ...#. ..#.. ..... ..#.. ..... .....",
    "@": ".###. #...# ....# .##.# #.#.# #.#.# .###. ..... .....",
    "A": ".###. #...# #...# ##### #...# #...# #...# ..... .....",
    "B": "####. #...# #...# ####. #...# #...# ####. ..... .....",
    "C": ".###. #...# #.... #.... #.... #...# .###. ..... .....",
    "D": "###.. #..#. #...# #...# #...# #..#. ###.. ..... .....",
    "E": "##### #.... #.... ####. #.... #.... ##### ..... .....",
    "F": "##### #.... #.... ####. #.... #.... #.... ..... .....",
    "G": ".###. #...# #.... #.### #...# #...# .#### ..... .....",
    "H": "#...# #...# #...# ##### #...# #...# #...# ..... .....",
    "I": ".###. ..#.. ..#.. ..#.. ..#.. ..#.. .###. ..... .....",
    "J": "..### ...#. ...#. ...#. ...#. #..#. .##.. ..... .....",
    "K": "#...# #..#. #.#.. ##... #.#.. #..#. #...# ..... .....",
    "L": "#.... #.... #.... #.... #.... #.... ##### ..... .....",
    "M": "#...# ##.## #.#.# #.#.# #...# #...# #...# ..... .....",
    "N": "#...# #...# ##..# #.#.# #..## #...# #...# ..... .....",
    "O": ".###. #...# #...# #...# #...# #...# .###. ..... .....",
    "P": "####. #...# #...# ####. #.... #.... #.... ..... .....",
    "Q": ".###. #...# #...# #...# #.#.# #..#. .##.# ..... .....",
    "R": "####. #...# #...# ####. #.#.. #..#. #...# ..... .....",
    "S": ".#### #.... #.... .###. ....# ....# ####. ..... .....",
    "T": "##### ..#.. ..#.. ..#.. ..#.. ..#.. ..#.. ..... .....",
    "U": "#...# #...# #...# #...# #...# #...# .###. ..... .....",
    "V": "#...# #...# #...# #...# #...# .#.#. ..#.. ..... .....",
    "W": "#...# #...# #...# #.#.# #.#.# #.#.# .#.#. ..... .....",
    "X": "#...# #...# .#.#. ..#.. .#.#. #...# #...# ..... .....",
    "Y": "#...# #...# #...# .#.#. ..#.. ..#.. ..#.. ..... .....",
    "Z": "##### ....# ...#. ..#.. .#... #.... ##### ..... .....",
    "[": ".##.. .#... .#... .#... .#... .#... .#... .#... .##..",
    "\\": "..... #.... .#... ..#.. ...#. ....# ..... ..... .....",
    "]": ".##.. ..#.. ..#.. ..#.. ..#.. ..#.. ..#.. ..#.. .##..",
    "^": "..#.. .#.#. ..... ..... ..... ..... ..... ..... .....",
    "_": "..... ..... ..... ..... ..... ..... ..... ..... ####.",
    "`": ".#... ..#.. ..... ..... ..... ..... ..... ..... .....",
    "a": "..... ..... .###. ....# .#### #...# .#### ..... .....",
    "b": "#.... #.... #.##. ##..# #...# #...# ####. ..... .....",
    "c": "..... ..... .###. #.... #.... #.... .###. ..... .....",
    "d": "....# ....# .##.# #..## #...# #...# .#### ..... .....",
    "e": "..... ..... .###. #...# ##### #.... .###. ..... .....",
    "f": "..##. .#... ###.. .#... .#... .#... .#... ..... .....",
    "g": "..... ..... .#### #...# #...# #...# .#### ....# .###.",
    "h": "#.... #.... #.##. ##..# #...# #...# #...# ..... .....",
    "i": "..#.. ..... ..#.. ..#.. ..#.. ..#.. ..#.. ..... .....",
    "j": "...#. ..... ...#. ...#. ...#. ...#. ...#. #..#. .##..",
    "k": "#.... #.... #..#. #.#.. ##... #.#.. #..#. ..... .....",
    "l": ".#... .#... .#... .#... .#... .#... ..#.. ..... .....",
    "m": "..... ..... ##.#. #.#.# #.#.# #.#.# #.#.# ..... .....",
    "n": "..... ..... #.##. ##..# #...# #...# #...# ..... .....",
    "o": "..... ..... .###. #...# #...# #...# .###. ..... .....",
    "p": "..... ..... ####. #...# #...# #...# ####. #.... #....",
    "q": "..... ..... .#### #...# #...# #...# .#### ....# ....#",
    "r": "..... ..... #.##. ##... #.... #.... #.... ..... .....",
    "s": "..... ..... .#### #.... .###. ....# ####. ..... .....",
    "t": "..... .#... ###.. .#... .#... .#... ..##. ..... .....",
    "u": "..... ..... #...# #...# #...# #..## .##.# ..... .....",
    "v": "..... ..... #...# #...# #...# .#.#. ..#.. ..... .....",
    "w": "..... ..... #...# #...# #.#.# #.#.# .#.#. ..... .....",
    "x": "..... ..... #...# .#.#. ..#.. .#.#. #...# ..... .....",
    "y": "..... ..... #...# #...# #...# #...# .#### ....# .###.",
    "z": "..... ..... ##### ...#. ..#.. .#... ##### ..... .....",
    "{": "..##. ..#.. ..#.. ..#.. .#... ..#.. ..#.. ..#.. ..##.",
    "|": "..#.. ..#.. ..#.. ..#.. ..#.. ..#.. ..#.. ..#.. ..#..",
    "}": ".##.. ..#.. ..#.. ..#.. ...#. ..#.. ..#.. ..#.. .##..",
    "~": "..... ..... .#... #.#.# ...#. ..... ..... ..... .....",
}

# Monospace overrides: a 1 px `i` / 2 px `l` reads well proportionally but looks lost in a 5 px cell.
_MONO_ART: dict[str, str] = {
    "i": "..#.. ..... .##.. ..#.. ..#.. ..#.. .###. ..... .....",
    "l": ".##.. ..#.. ..#.. ..#.. ..#.. ..#.. .###. ..... .....",
}

# Digits keep the full cell in proportional text so scores and timers do not jitter.
_TABULAR = frozenset("0123456789")


def _parse(art: str) -> tuple[int, ...]:
    rows = art.split()
    if len(rows) != GLYPH_H or any(len(r) != GLYPH_W for r in rows):
        raise InputError(f"bad glyph art {art!r}")
    return tuple(int(r.replace("#", "1").replace(".", "0"), 2) for r in rows)


GLYPHS: dict[str, tuple[int, ...]] = {ch: _parse(art) for ch, art in _GLYPH_ART.items()}
MONO_GLYPHS: dict[str, tuple[int, ...]] = {**GLYPHS, **{ch: _parse(art) for ch, art in _MONO_ART.items()}}
FALLBACK = "?"

_BITS = np.array([1 << (GLYPH_W - 1 - i) for i in range(GLYPH_W)], dtype=np.int64)


def _masks(glyphs: dict[str, tuple[int, ...]]) -> dict[str, np.ndarray]:
    return {ch: (np.array(rows, dtype=np.int64)[:, None] & _BITS[None, :]) != 0 for ch, rows in glyphs.items()}


_GLYPH_MASKS: dict[str, np.ndarray] = _masks(GLYPHS)
_MONO_MASKS: dict[str, np.ndarray] = _masks(MONO_GLYPHS)


def _ink_span(ch: str) -> tuple[int, int]:
    """(first column, width) a proportional glyph occupies in its 5-column art."""
    if ch == " ":
        return 0, SPACE_WIDTH
    if ch in _TABULAR:
        return 0, GLYPH_W
    cols = np.flatnonzero(_GLYPH_MASKS[ch].any(axis=0))
    return int(cols[0]), int(cols[-1] - cols[0] + 1)


_SPANS: dict[str, tuple[int, int]] = {ch: _ink_span(ch) for ch in GLYPHS}


def _check_scale(scale: int) -> int:
    if isinstance(scale, bool) or int(scale) != scale or int(scale) < 1:
        raise InputError(f"scale must be an integer >= 1, got {scale!r}", param="scale")
    return int(scale)


def _norm_line(line: str) -> str:
    return "".join(ch if ch in GLYPHS else (" " if ch == "\t" else FALLBACK) for ch in line)


def _lines(text: str) -> list[str]:
    return [_norm_line(ln) for ln in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")]


def glyph_width(ch: str, mono: bool = False) -> int:
    """Ink width of one character at scale 1 (unknown characters measure as ``?``)."""
    ch = _norm_line(ch[:1]) if ch else " "
    return GLYPH_W if mono else _SPANS[ch][1]


def glyph_advance(ch: str, mono: bool = False) -> int:
    """Pen advance of one character at scale 1: its ink width plus the 1 px letter gap."""
    return ADVANCE if mono else glyph_width(ch) + 1


def line_width(line: str, scale: int = 1, mono: bool = False) -> int:
    """Pixel width of a single line (no newline handling): the advances minus the trailing letter gap."""
    s = _check_scale(scale)
    if not line:
        return 0
    return (sum(glyph_advance(ch, mono) for ch in _norm_line(line)) - 1) * s


def text_width(text: str, scale: int = 1, mono: bool = False) -> int:
    """Exact pixel width of `text` (max line width for multi-line text, 0 for empty text)."""
    s = _check_scale(scale)
    if not text:
        return 0
    return max(line_width(ln, s, mono) for ln in _lines(text))


def text_height(text: str, scale: int = 1) -> int:
    """Exact pixel height of `text`: the glyph cell (caps + descender) plus one line height per extra line."""
    s = _check_scale(scale)
    if not text:
        return 0
    return ((len(_lines(text)) - 1) * LINE_HEIGHT + GLYPH_H) * s


def text_mask(text: str, scale: int = 1, mono: bool = False) -> np.ndarray:
    """Boolean ink mask (H, W) of `text` at integer `scale`; row 0 is the top of the caps."""
    s = _check_scale(scale)
    lines = _lines(text) if text else []
    w1 = max((line_width(ln, 1, mono) for ln in lines), default=0)
    h1 = (len(lines) - 1) * LINE_HEIGHT + GLYPH_H if lines else 0
    mask = np.zeros((h1, w1), dtype=bool)
    masks = _MONO_MASKS if mono else _GLYPH_MASKS
    for li, ln in enumerate(lines):
        y = li * LINE_HEIGHT
        x = 0
        for ch in ln:
            x0, w = (0, GLYPH_W) if mono else _SPANS[ch]
            mask[y:y + GLYPH_H, x:x + w] |= masks[ch][:, x0:x0 + w]
            x += (ADVANCE if mono else w + 1)
    if s > 1:
        mask = np.repeat(np.repeat(mask, s, axis=0), s, axis=1)
    return mask


def _rgb(color) -> tuple[int, int, int]:
    c = tuple(int(v) for v in color)
    if len(c) < 3 or any(not 0 <= v <= 255 for v in c[:3]):
        raise InputError(f"color must be an (r, g, b) tuple of 0..255 ints, got {color!r}", param="color")
    return c[0], c[1], c[2]


def render_text(text: str, color: tuple[int, int, int] = DEFAULT_COLOR, scale: int = 1,
                mono: bool = False) -> Image.Image:
    """Render `text` (``\\n`` = new line) as an RGBA image with binary alpha and a single ink color."""
    rgb = _rgb(color)
    mask = text_mask(text, scale, mono)
    arr = np.zeros(mask.shape + (4,), dtype=np.uint8)
    arr[mask] = (*rgb, 255)
    return Image.fromarray(arr, "RGBA")


def draw_text(
    im: Image.Image,
    xy: tuple[int, int],
    text: str,
    color: tuple[int, int, int] = DEFAULT_COLOR,
    scale: int = 1,
    mono: bool = False,
) -> None:
    """Blit crisp pixel glyphs onto `im` in place with top-left at `xy`, clipped to the image bounds.

    Ink pixels are set to exactly `color` (alpha 255 on RGBA/LA images); every other pixel is untouched.
    """
    rgb = _rgb(color)
    mask = text_mask(text, scale, mono)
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
# 2: 5x9 cell with descenders, proportional spacing, tight metrics (effects overhang via offsets).
FONT_MANIFEST_VERSION = 2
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
            raise InputError(f"{label} must be a '#rrggbb' hex string or an (r, g, b) tuple, got {value!r}", param=label)
        h = m.group(1)
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    try:
        items = list(value)
    except TypeError:
        raise InputError(f"{label} must be a '#rrggbb' hex string or an (r, g, b) tuple, got {value!r}", param=label) from None
    if len(items) not in (3, 4) or any(isinstance(v, (bool, float)) or not isinstance(v, (int, np.integer))
                                       for v in items):
        raise InputError(f"{label} must be an (r, g, b) tuple of 0..255 ints, got {value!r}", param=label)
    rgb = tuple(int(v) for v in items[:3])
    if any(not 0 <= v <= 255 for v in rgb):
        raise InputError(f"{label} must be an (r, g, b) tuple of 0..255 ints, got {value!r}", param=label)
    return rgb[0], rgb[1], rgb[2]


def _hex_color(rgb: tuple[int, int, int] | None) -> str | None:
    return None if rgb is None else "#%02x%02x%02x" % rgb


def _font_layout(scale: int, outline: bool, shadow: bool) -> dict:
    """Atlas and metric geometry (scaled px).

    Metrics are the plain font's whatever the effects (tight metrics): an outline or shadow overhangs the
    glyph's pen box through a negative `xoffset` (left), the 2 px leading (top) and the next glyph's gap
    (right). So outlined text lays out exactly like plain text and two outlined glyphs keep a 1 px
    (scaled) ink gap, filled by their shared outline.
    """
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
        "advance": ADVANCE * s,
        "size": GLYPH_H * s,
        "base": (LEADING + CAP_HEIGHT) * s,
        "line_height": LINE_HEIGHT * s,
        "xoffset": -ext_l * s,
        "yoffset": (LEADING - ext_t) * s,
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


def _glyph_cell(ch: str, rgb, outline_rgb, shadow_rgb, scale: int, mono: bool = False) -> np.ndarray:
    """RGBA glyph rect: foreground > 8-connected 1px outline > (+1, +1) drop shadow, all scaled by `scale`.

    The rect is as wide as the glyph's ink (the full 5 px cell with `mono`) plus the effect margins.
    """
    ext_l = ext_t = 1 if outline_rgb is not None else 0
    ext_r = ext_b = (1 if outline_rgb is not None else 0) + (1 if shadow_rgb is not None else 0)
    x0, w = (0, GLYPH_W) if mono else _SPANS[ch]
    glyph = (_MONO_MASKS if mono else _GLYPH_MASKS)[ch][:, x0:x0 + w]
    h1, w1 = GLYPH_H + ext_t + ext_b, w + ext_l + ext_r
    fg = np.zeros((h1, w1), dtype=bool)
    fg[ext_t:ext_t + GLYPH_H, ext_l:ext_l + w] = glyph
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


def _fnt_text(name: str, image: str, lay: dict, chars: list[dict]) -> str:
    lines = [
        f'info face="{name}" size={lay["size"]} bold=0 italic=0 charset="" unicode=1 stretchH=100 '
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
    mono: bool = False,
) -> dict:
    """Export the built-in pixel font as an AngelCode BMFont text `.fnt` + atlas `.png` + `.json`.

    - `color` / `outline` / `shadow` accept `'#rrggbb'` hex strings or `(r, g, b)` tuples.
    - `scale` is an integer 1..16; every effect is 1px * `scale` thick.
    - `mono` exports the monospace variant (every glyph advances 6 px * `scale`); the default is
      proportional (each glyph advances by its ink width + 1 px, digits stay tabular).
    - `outline` adds an 8-connected outline around the ink (never overwriting it); `shadow` adds a drop shadow at
      (+scale, +scale) behind the ink and the outline. Glyph rects grow so effects are never clipped.
    - Tight metrics: `size` (the em: caps + descender = 9 px * `scale`), `lineHeight` (11 px * `scale`) and
      `base` (9 px * `scale`: 2 px leading + 7 px caps) are the plain font's whatever the effects; effects
      overhang through `xoffset` (-1 px * `scale` with an outline) and `yoffset`. Outlined glyphs keep a
      1 px * `scale` ink gap, which their shared outline fills.
    - All 95 printable ASCII glyphs (32..126, including the blank space rect) are packed row-major into a
      16-column grid with at least 1px transparent padding around every rect, so texture sampling never bleeds.
    - Pixels are binary alpha (0 / 255) and only ever transparent or one of color / outline / shadow.

    In Godot 4, set the font size to the exported `size` (9 * `scale`; a generated `mode8 ui` Theme does
    this) to draw it 1:1.

    Writes `<name>.png` (when "png" or "fnt" is requested; the `.fnt` page references it), `<name>.fnt` and
    `<name>_font.json` (the metrics; `_font` keeps it from colliding with a `mode8 ui` kit's
    `<name>_ui.json` in a shared folder). Everything is validated before any file is written. Output is
    byte-deterministic. The report carries `size` (the Godot font size that draws the font 1:1).
    """
    validate_output_name(name, "font name")
    if isinstance(scale, bool) or not isinstance(scale, (int, np.integer)) or not 1 <= int(scale) <= MAX_EXPORT_SCALE:
        raise InputError(f"scale must be an integer in 1..{MAX_EXPORT_SCALE}, got {scale!r}", param="scale")
    scale = int(scale)
    if not isinstance(mono, bool):
        raise InputError(f"mono must be true or false, got {mono!r}", param="mono")
    if isinstance(formats, str) or not isinstance(formats, (tuple, list)):
        raise InputError(f"formats must be a list/tuple drawn from {FONT_EXPORT_FORMATS}, got {formats!r}", param="formats")
    if not formats:
        raise InputError("formats must not be empty", param="formats")
    for f in formats:
        if f not in FONT_EXPORT_FORMATS:
            raise InputError(f"unknown font export format {f!r} (expected one of {FONT_EXPORT_FORMATS})", param="formats")
    if not isinstance(out_dir, (str, os.PathLike)) or not str(out_dir):
        raise InputError("out_dir must be a non-empty path", param="out_dir")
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
        cell = _glyph_cell(ch, rgb, outline_rgb, shadow_rgb, scale, mono)
        atlas[y:y + cell.shape[0], x:x + cell.shape[1]] = cell
        chars.append({"code": code, "char": ch, "x": x, "y": y, "width": int(cell.shape[1]),
                      "height": int(cell.shape[0]), "xoffset": lay["xoffset"], "yoffset": lay["yoffset"],
                      "xadvance": glyph_advance(ch, mono) * scale})

    out_dir = os.fspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    image_name = f"{name}.png"
    result: dict = {"name": name, "out_dir": out_dir, "files": [], "png": None, "fnt": None, "json": None,
                    "glyph_count": len(chars), "atlas_size": [lay["atlas_w"], lay["atlas_h"]], "scale": scale,
                    "line_height": lay["line_height"], "size": lay["size"], "mono": mono}
    if "png" in formats or "fnt" in formats:
        path = os.path.join(out_dir, image_name)
        _fsio.save_image(path, Image.fromarray(atlas, "RGBA"), format="PNG")
        result["png"] = path
        result["files"].append(path)
    if "fnt" in formats:
        path = os.path.join(out_dir, f"{name}.fnt")
        _fsio.write_text(path, _fnt_text(name, image_name, lay, chars))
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
            "mono": mono,
            "size": lay["size"],
            "glyph_w": GLYPH_W * scale,
            "glyph_h": GLYPH_H * scale,
            "cap_height": CAP_HEIGHT * scale,
            "descent": DESCENT * scale,
            "cell_w": cw,
            "cell_h": chh,
            "advance": lay["advance"],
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
    "CAP_HEIGHT",
    "DEFAULT_COLOR",
    "DESCENT",
    "FONT_EXPORT_FORMATS",
    "GLYPHS",
    "GLYPH_H",
    "GLYPH_W",
    "LEADING",
    "LINE_HEIGHT",
    "MONO_GLYPHS",
    "draw_text",
    "export_font",
    "glyph_advance",
    "glyph_width",
    "line_width",
    "render_text",
    "text_height",
    "text_mask",
    "text_width",
]
