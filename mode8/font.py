"""mode8.font: built-in crisp pixel bitmap font (ASCII 32..126 + Latin-1 160..255), proportional and kerned.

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

Latin-1: accented letters are composed from the base letter and a mark. Marks over capitals use the 2 px
of leading above the caps (:data:`ACCENT_H`), marks over lowercase sit one row above the x-height with a
1 px gap, so accents never collide with the descenders of the line above. Typographic punctuation outside
Latin-1 (curly quotes, dashes, ellipsis) is drawn with its ASCII equivalent.

Kerning: pairs whose ink profiles leave a wide gap (``To``, ``Ty``, ``LT``, ``P.``, ``r.``) are pulled
together by 1-2 px, never closer than one empty column, including diagonally (:func:`kerning`). Mono text
is never kerned. The exported `.fnt` carries the same table as BMFont `kerning` lines.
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
ACCENT_H = 2       # rows above the caps an accent may use (inside the line's leading)
MAX_KERN = 2       # the most a pair is tightened, in px at scale 1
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
    "Y": "#...# #...# .#.#. ..#.. ..#.. ..#.. ..#.. ..... .....",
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

# Latin-1 supplement (160..255): symbols and the letters that are not a base letter plus a mark.
_LATIN1_ART: dict[str, str] = {
    " ": "..... ..... ..... ..... ..... ..... ..... ..... .....",   # no-break space
    "¡": "..... ..... ..#.. ..... ..#.. ..#.. ..#.. ..#.. ..#..",
    "¢": "..... ..#.. .###. #.#.. #.#.. #.#.. .###. ..#.. .....",
    "£": "..##. .#..# .#... ####. .#... .#... ##### ..... .....",
    "¤": "..... #...# .###. .#.#. .###. #...# ..... ..... .....",
    "¥": "#...# .#.#. ..#.. ##### ..#.. ##### ..#.. ..... .....",
    "¦": "..#.. ..#.. ..#.. ..... ..#.. ..#.. ..#.. ..... .....",
    "§": ".###. #.... .##.. #..#. .##.. ...#. ###.. ..... .....",
    "¨": ".#.#. ..... ..... ..... ..... ..... ..... ..... .....",
    "©": ".###. #...# #.#.# ##..# #.#.# #...# .###. ..... .....",
    "ª": ".##.. ..#.. .##.. #.#.. .##.. ..... ###.. ..... .....",
    "«": "..... ..... ..... .#.#. #.#.. .#.#. ..... ..... .....",
    "¬": "..... ..... ..... ##### ....# ....# ..... ..... .....",
    "­": "..... ..... ..... .###. ..... ..... ..... ..... .....",  # soft hyphen
    "®": ".###. #...# ###.# ##.## ###.# #.#.# .###. ..... .....",
    "¯": ".###. ..... ..... ..... ..... ..... ..... ..... .....",
    "°": ".#... #.#.. .#... ..... ..... ..... ..... ..... .....",
    "±": "..#.. ..#.. ##### ..#.. ..#.. ..... ##### ..... .....",
    "²": "##... ..#.. .#... ###.. ..... ..... ..... ..... .....",
    "³": "###.. .##.. ..#.. ##... ..... ..... ..... ..... .....",
    "´": "...#. ..#.. ..... ..... ..... ..... ..... ..... .....",
    "µ": "..... ..... #...# #...# #...# #..## ###.# #.... #....",
    "¶": ".#### ###.# ###.# .##.# ..#.# ..#.# ..#.# ..... .....",
    "·": "..... ..... ..... ..#.. ..... ..... ..... ..... .....",
    "¸": "..... ..... ..... ..... ..... ..... ..... ..#.. .##..",
    "¹": ".#... ##... .#... ###.. ..... ..... ..... ..... .....",
    "º": ".#... #.#.. .#... ..... ###.. ..... ..... ..... .....",
    "»": "..... ..... ..... #.#.. .#.#. #.#.. ..... ..... .....",
    "¼": "#.... #...# #..#. ..#.. .#.#. #.##. ..##. ...#. .....",
    "½": "#.... #...# #..#. ..#.. .#.## #...# ...#. ..### .....",
    "¾": "##... .#..# ##.#. ..#.. .#.#. #.##. ..##. ...#. .....",
    "¿": "..... ..... ..#.. ..... ..#.. .#... #.... #...# .###.",
    "Æ": ".#### #.#.. #.#.. ##### #.#.. #.#.. #.### ..... .....",
    "Ð": "####. .#..# .#..# ###.# .#..# .#..# ####. ..... .....",
    "×": "..... ..... #...# .#.#. ..#.. .#.#. #...# ..... .....",
    "Ø": ".#### #..## #.#.# #.#.# #.#.# ##..# ####. ..... .....",
    "Þ": "#.... ####. #...# #...# ####. #.... #.... ..... .....",
    "ß": ".##.. #..#. #.#.. #..#. #...# #...# #.##. ..... .....",
    "æ": "..... ..... ##.#. ..#.# .#### #.#.. .#.## ..... .....",
    "ð": ".##.. ...#. .#### ....# .#### #...# .###. ..... .....",
    "÷": "..... ..#.. ..... ##### ..... ..#.. ..... ..... .....",
    "ø": "..... ..... .#### #..## #.#.# ##..# ####. ..... .....",
    "þ": "#.... #.... ####. #...# #...# #...# ####. #.... #....",
}

# Marks over capitals occupy the 2 rows above the caps (rows -2, -1); marks over lowercase sit at rows
# -1 and 0, leaving row 1 empty above the x-height (row 2). The ring and cedilla are drawn per case.
_MARK_CAP: dict[str, tuple[str, str]] = {
    "grave": (".#...", "..#.."), "acute": ("...#.", "..#.."), "circumflex": ("..#..", ".#.#."),
    "tilde": (".##.#", "#..#."), "diaeresis": (".#.#.", "....."),
    # the ring sits on the capital's apex, which closes it (a 3-wide cap, unlike the circumflex's point)
    "ring": (".###.", ".#.#."),
}
_MARK_LOW: dict[str, tuple[str, str]] = {
    "grave": (".#...", "..#.."), "acute": ("...#.", "..#.."), "circumflex": ("..#..", ".#.#."),
    "tilde": (".##.#", "#..#."), "diaeresis": (".....", ".#.#."), "ring": ("..#..", ".#.#."),
}
_COMPOSED: dict[str, tuple[str, str]] = {}
for _base, _marks in (("A", "ÀÁÂÃÄÅ"), ("E", "ÈÉÊË"), ("I", "ÌÍÎÏ"), ("O", "ÒÓÔÕÖ"), ("U", "ÙÚÛÜ"),
                      ("a", "àáâãäå"), ("e", "èéêë"), ("i", "ìíîï"), ("o", "òóôõö"), ("u", "ùúûü")):
    for _ch, _mark in zip(_marks, ("grave", "acute", "circumflex", "tilde", "diaeresis", "ring")
                          if len(_marks) == 6 else ("grave", "acute", "circumflex", "diaeresis")
                          if len(_marks) == 4 else ("grave", "acute", "circumflex", "tilde", "diaeresis")):
        _COMPOSED[_ch] = (_base, _mark)
_COMPOSED.update({"Ñ": ("N", "tilde"), "ñ": ("n", "tilde"), "Ý": ("Y", "acute"), "ý": ("y", "acute"),
                  "ÿ": ("y", "diaeresis"), "Ç": ("C", "cedilla"), "ç": ("c", "cedilla")})
_DOTLESS_I = "..... ..... ..#.. ..#.. ..#.. ..#.. ..#.. ..... ....."

# Characters outside the font drawn with their ASCII look-alike (curly quotes, dashes, ellipsis, ...).
_TYPO_ALIASES: dict[str, str] = {
    "‘": "'", "’": "'", "‚": ",", "“": '"', "”": '"', "„": '"',
    "–": "-", "—": "-", "−": "-", "…": "...", "•": "·", " ": " ",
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


def _bits(row: str) -> int:
    return int(row.replace("#", "1").replace(".", "0"), 2)


def _compose(ch: str) -> tuple[int, ...]:
    """11 rows (2 above the caps + the 9-row cell) of a Latin-1 letter composed from base + mark."""
    base, mark = _COMPOSED[ch]
    cell = list(_parse(_DOTLESS_I if base == "i" else _GLYPH_ART[base]))
    above = [0, 0]
    if mark == "cedilla":
        cell[7] |= _bits("..#..")
        cell[8] |= _bits(".##..")
    elif base.isupper():
        a, b = _MARK_CAP[mark]
        above = [_bits(a), _bits(b)]
    else:
        a, b = _MARK_LOW[mark]
        above[1] = _bits(a)
        cell[0] |= _bits(b)
        if mark == "ring":
            cell[1] |= _bits("..#..")
    return tuple(above) + tuple(cell)


def _full(art: dict[str, str]) -> dict[str, tuple[int, ...]]:
    out = {ch: (0, 0) + _parse(a) for ch, a in art.items()}
    for ch in _COMPOSED:
        out[ch] = _compose(ch)
    return out


_FULL: dict[str, tuple[int, ...]] = _full({**_GLYPH_ART, **_LATIN1_ART})
_FULL_MONO: dict[str, tuple[int, ...]] = {**_FULL, **{ch: (0, 0) + _parse(a) for ch, a in _MONO_ART.items()}}
GLYPHS: dict[str, tuple[int, ...]] = {ch: rows[ACCENT_H:] for ch, rows in _FULL.items()}
MONO_GLYPHS: dict[str, tuple[int, ...]] = {ch: rows[ACCENT_H:] for ch, rows in _FULL_MONO.items()}
# rows above the caps (rows -2, -1) of the glyphs that use them (accented letters)
GLYPHS_ABOVE: dict[str, tuple[int, int]] = {ch: rows[:ACCENT_H] for ch, rows in _FULL.items() if any(rows[:ACCENT_H])}
FALLBACK = "?"

_BITS = np.array([1 << (GLYPH_W - 1 - i) for i in range(GLYPH_W)], dtype=np.int64)
_FULL_H = ACCENT_H + GLYPH_H


def _masks(glyphs: dict[str, tuple[int, ...]]) -> dict[str, np.ndarray]:
    """(11, 5) bool masks: rows 0-1 above the caps, row 2 the top of the caps."""
    return {ch: (np.array(rows, dtype=np.int64)[:, None] & _BITS[None, :]) != 0 for ch, rows in glyphs.items()}


_GLYPH_MASKS: dict[str, np.ndarray] = _masks(_FULL)
_MONO_MASKS: dict[str, np.ndarray] = _masks(_FULL_MONO)


def _ink_span(ch: str) -> tuple[int, int]:
    """(first column, width) a proportional glyph occupies in its 5-column art."""
    if ch in (" ", "\u00a0"):
        return 0, SPACE_WIDTH
    if ch in _TABULAR:
        return 0, GLYPH_W
    cols = np.flatnonzero(_GLYPH_MASKS[ch].any(axis=0))
    return int(cols[0]), int(cols[-1] - cols[0] + 1)


_SPANS: dict[str, tuple[int, int]] = {ch: _ink_span(ch) for ch in GLYPHS}

# --- kerning -------------------------------------------------------------------------------------
_KERN_LEFT = frozenset(ch for ch in GLYPHS if ch.isalpha())
_KERN_RIGHT = frozenset(ch for ch in GLYPHS if ch.isalpha()) | frozenset(".,'\"-:;!?\u00b7\u00bb")


def _profile(ch: str) -> tuple[list[int | None], list[int | None]]:
    """Per row (11 rows): the rightmost and leftmost ink column of a proportional glyph (None = empty)."""
    x0, w = _SPANS[ch]
    m = _GLYPH_MASKS[ch][:, x0:x0 + w]
    right, left = [], []
    for row in m:
        idx = np.flatnonzero(row)
        right.append(int(idx[-1]) if len(idx) else None)
        left.append(int(idx[0]) if len(idx) else None)
    return right, left


def _pair_kern(a: str, b: str, profiles) -> int:
    """How many px `b` may move left after `a` and still keep one empty column from every ink pixel of
    `a`, including diagonal neighbours (0 .. MAX_KERN)."""
    ra, _ = profiles[a]
    _, lb = profiles[b]
    adv = _SPANS[a][1] + 1
    gap = None
    for r, xa in enumerate(ra):
        if xa is None:
            continue
        for r2 in (r - 1, r, r + 1):
            if 0 <= r2 < _FULL_H and lb[r2] is not None:
                g = adv + lb[r2] - xa
                gap = g if gap is None else min(gap, g)
    if gap is None:
        return 0
    return max(0, min(MAX_KERN, gap - 2))


def _build_kerning() -> dict[tuple[str, str], int]:
    profiles = {ch: _profile(ch) for ch in _KERN_LEFT | _KERN_RIGHT}
    out: dict[tuple[str, str], int] = {}
    for a in sorted(_KERN_LEFT):
        for b in sorted(_KERN_RIGHT):
            k = _pair_kern(a, b, profiles)
            if k:
                out[(a, b)] = -k
    return out


KERNING: dict[tuple[str, str], int] = _build_kerning()


def kerning(a: str, b: str, mono: bool = False) -> int:
    """Kerning (px at scale 1, <= 0) between two adjacent characters; always 0 for mono text."""
    if mono:
        return 0
    return KERNING.get((a, b), 0)


def _check_scale(scale: int) -> int:
    if isinstance(scale, bool) or int(scale) != scale or int(scale) < 1:
        raise InputError(f"scale must be an integer >= 1, got {scale!r}", param="scale")
    return int(scale)


def _norm_line(line: str) -> str:
    out = []
    for ch in line:
        if ch in GLYPHS:
            out.append(ch)
        elif ch == "\t":
            out.append(" ")
        else:
            out.append(_TYPO_ALIASES.get(ch, FALLBACK))
    return "".join(out)


def _lines(text: str) -> list[str]:
    return [_norm_line(ln) for ln in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")]


def glyph_width(ch: str, mono: bool = False) -> int:
    """Ink width of one character at scale 1 (unknown characters measure as ``?``)."""
    ch = _norm_line(ch[:1])[:1] if ch else " "
    return GLYPH_W if mono else _SPANS[ch][1]


def glyph_advance(ch: str, mono: bool = False) -> int:
    """Pen advance of one character at scale 1: its ink width plus the 1 px letter gap (no kerning)."""
    return ADVANCE if mono else glyph_width(ch) + 1


def _pens(line: str, mono: bool, kern: bool) -> tuple[list[int], int]:
    """Pen x of every glyph of a normalized line (scale 1) and the line's width."""
    xs, x, prev = [], 0, None
    for ch in line:
        if prev is not None and kern and not mono:
            x += KERNING.get((prev, ch), 0)
        xs.append(x)
        x += ADVANCE if mono else _SPANS[ch][1] + 1
        prev = ch
    return xs, (x - 1 if line else 0)


def line_width(line: str, scale: int = 1, mono: bool = False, kern: bool = True) -> int:
    """Pixel width of a single line (no newline handling): the advances (kerned unless `kern` is False
    or `mono`) minus the trailing letter gap."""
    s = _check_scale(scale)
    if not line:
        return 0
    return _pens(_norm_line(line), mono, kern)[1] * s


def text_width(text: str, scale: int = 1, mono: bool = False, kern: bool = True) -> int:
    """Exact pixel width of `text` (max line width for multi-line text, 0 for empty text)."""
    s = _check_scale(scale)
    if not text:
        return 0
    return max(line_width(ln, s, mono, kern) for ln in _lines(text))


def _top_overhang(lines: list[str], mono: bool) -> int:
    """Rows of accent ink above the first line's caps (0 or ACCENT_H)."""
    masks = _MONO_MASKS if mono else _GLYPH_MASKS
    if lines and any(masks[ch][:ACCENT_H].any() for ch in lines[0]):
        return ACCENT_H
    return 0


def text_height(text: str, scale: int = 1, mono: bool = False) -> int:
    """Exact pixel height of `text`: the glyph cell (caps + descender) plus one line height per extra
    line, plus :data:`ACCENT_H` when the first line carries accents above its caps."""
    s = _check_scale(scale)
    if not text:
        return 0
    lines = _lines(text)
    return ((len(lines) - 1) * LINE_HEIGHT + GLYPH_H + _top_overhang(lines, mono)) * s


def text_top(text: str, scale: int = 1, mono: bool = False) -> int:
    """Rows of the :func:`text_mask` above the top of the first line's caps (accents), at `scale`."""
    s = _check_scale(scale)
    return _top_overhang(_lines(text), mono) * s if text else 0


def text_mask(text: str, scale: int = 1, mono: bool = False, kern: bool = True) -> np.ndarray:
    """Boolean ink mask (H, W) of `text` at integer `scale`. Row :func:`text_top` is the top of the first
    line's caps (row 0 unless the first line carries accents above its capitals)."""
    s = _check_scale(scale)
    lines = _lines(text) if text else []
    top = _top_overhang(lines, mono)
    layout = [_pens(ln, mono, kern) for ln in lines]
    w1 = max((w for _, w in layout), default=0)
    h1 = (len(lines) - 1) * LINE_HEIGHT + GLYPH_H + top if lines else 0
    mask = np.zeros((h1 + ACCENT_H, max(w1, 1)), dtype=bool)   # one spare band above for clipping
    masks = _MONO_MASKS if mono else _GLYPH_MASKS
    for li, (ln, (xs, _w)) in enumerate(zip(lines, layout)):
        y = ACCENT_H + top + li * LINE_HEIGHT - ACCENT_H     # row of the glyph's first (accent) row
        for ch, x in zip(ln, xs):
            x0, w = (0, GLYPH_W) if mono else _SPANS[ch]
            mask[y:y + _FULL_H, x:x + w] |= masks[ch][:, x0:x0 + w]
    mask = mask[ACCENT_H:, :w1]
    if s > 1:
        mask = np.repeat(np.repeat(mask, s, axis=0), s, axis=1)
    return mask


def _rgb(color) -> tuple[int, int, int]:
    c = tuple(int(v) for v in color)
    if len(c) < 3 or any(not 0 <= v <= 255 for v in c[:3]):
        raise InputError(f"color must be an (r, g, b) tuple of 0..255 ints, got {color!r}", param="color")
    return c[0], c[1], c[2]


def render_text(text: str, color: tuple[int, int, int] = DEFAULT_COLOR, scale: int = 1,
                mono: bool = False, kern: bool = True) -> Image.Image:
    """Render `text` (``\\n`` = new line) as an RGBA image with binary alpha and a single ink color
    (accents above the first line's capitals included: the caps start at row :func:`text_top`)."""
    rgb = _rgb(color)
    mask = text_mask(text, scale, mono, kern)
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
    kern: bool = True,
) -> None:
    """Blit crisp pixel glyphs onto `im` in place, the top of the first line's caps at `xy` (accents
    over capitals reach up to :data:`ACCENT_H` * `scale` rows above it), clipped to the image bounds.

    Ink pixels are set to exactly `color` (alpha 255 on RGBA/LA images); every other pixel is untouched.
    """
    rgb = _rgb(color)
    mask = text_mask(text, scale, mono, kern)
    if not mask.size:
        return
    x0, y0 = int(xy[0]), int(xy[1]) - text_top(text, scale, mono)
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
# 3: Latin-1 supplement (160..255; accented glyphs 2 px taller, reaching into the leading) and kerning.
FONT_MANIFEST_VERSION = 3
FONT_FIRST_CHAR = 32
FONT_LAST_CHAR = 126     # the ASCII block; the Latin-1 block follows (FONT_LATIN1)
FONT_LATIN1 = (160, 255)
FONT_CHARSETS = ("latin1", "ascii")
FONT_CODES: dict[str, tuple[int, ...]] = {
    "ascii": tuple(range(FONT_FIRST_CHAR, FONT_LAST_CHAR + 1)),
    "latin1": tuple(range(FONT_FIRST_CHAR, FONT_LAST_CHAR + 1)) + tuple(range(FONT_LATIN1[0], FONT_LATIN1[1] + 1)),
}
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


def _font_layout(scale: int, outline: bool, shadow: bool, count: int = FONT_LAST_CHAR - FONT_FIRST_CHAR + 1,
                 accents: bool = False) -> dict:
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
    cell_h = (GLYPH_H + (ACCENT_H if accents else 0) + ext_t + ext_b) * s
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


def _glyph_cell(ch: str, rgb, outline_rgb, shadow_rgb, scale: int, mono: bool = False) -> tuple[np.ndarray, int]:
    """RGBA glyph rect: foreground > 8-connected 1px outline > (+1, +1) drop shadow, all scaled by `scale`.

    The rect is as wide as the glyph's ink (the full 5 px cell with `mono`) plus the effect margins, and
    :data:`ACCENT_H` rows taller for a glyph with an accent above its caps. Returns (rect, rows above the
    caps at scale 1: 0 or ACCENT_H).
    """
    ext_l = ext_t = 1 if outline_rgb is not None else 0
    ext_r = ext_b = (1 if outline_rgb is not None else 0) + (1 if shadow_rgb is not None else 0)
    x0, w = (0, GLYPH_W) if mono else _SPANS[ch]
    full = (_MONO_MASKS if mono else _GLYPH_MASKS)[ch][:, x0:x0 + w]
    above = ACCENT_H if full[:ACCENT_H].any() else 0
    glyph = full[ACCENT_H - above:]
    gh = GLYPH_H + above
    h1, w1 = gh + ext_t + ext_b, w + ext_l + ext_r
    fg = np.zeros((h1, w1), dtype=bool)
    fg[ext_t:ext_t + gh, ext_l:ext_l + w] = glyph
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
    return arr, above


def _fnt_text(name: str, image: str, lay: dict, chars: list[dict], kernings: list[tuple[int, int, int]] = ()) -> str:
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
    if kernings:
        lines.append(f"kernings count={len(kernings)}")
        lines += [f"kerning first={a} second={b} amount={k}" for a, b, k in kernings]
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
    charset: str = "latin1",
    kern: bool = True,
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
    - `charset` ``"latin1"`` (default) exports printable ASCII (32..126) plus the Latin-1 supplement
      (160..255): 191 glyphs; ``"ascii"`` only the 95 ASCII ones. Glyphs are packed row-major into a
      16-column grid with at least 1px transparent padding around every rect, so texture sampling never
      bleeds. A glyph with an accent above its capital is :data:`ACCENT_H` * `scale` px taller and starts
      that much higher (`yoffset`), inside the line's leading.
    - `kern` (default, proportional only) writes the kerning table (:data:`KERNING`, * `scale`) as BMFont
      `kerning` lines and as `kernings` in the JSON.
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
    if charset not in FONT_CODES:
        raise InputError(f"unknown charset {charset!r}; choose from {', '.join(FONT_CHARSETS)}", param="charset")
    if not isinstance(kern, bool):
        raise InputError(f"kern must be true or false, got {kern!r}", param="kern")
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

    codes = FONT_CODES[charset]
    accents = any(chr(c) in GLYPHS_ABOVE for c in codes)
    lay = _font_layout(scale, outline_rgb is not None, shadow_rgb is not None, len(codes), accents)
    pad, cw, chh = lay["pad"], lay["cell_w"], lay["cell_h"]
    atlas = np.zeros((lay["atlas_h"], lay["atlas_w"], 4), dtype=np.uint8)
    chars: list[dict] = []
    for i, code in enumerate(codes):
        ch = chr(code)
        x = pad + (i % lay["cols"]) * (cw + pad)
        y = pad + (i // lay["cols"]) * (chh + pad)
        cell, above = _glyph_cell(ch, rgb, outline_rgb, shadow_rgb, scale, mono)
        atlas[y:y + cell.shape[0], x:x + cell.shape[1]] = cell
        chars.append({"code": code, "char": ch, "x": x, "y": y, "width": int(cell.shape[1]),
                      "height": int(cell.shape[0]), "xoffset": lay["xoffset"],
                      "yoffset": lay["yoffset"] - above * scale,
                      "xadvance": glyph_advance(ch, mono) * scale})
    present = {chr(c) for c in codes}
    kernings = [] if (mono or not kern) else sorted(
        (ord(a), ord(b), k * scale) for (a, b), k in KERNING.items() if a in present and b in present)

    out_dir = os.fspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    image_name = f"{name}.png"
    result: dict = {"name": name, "out_dir": out_dir, "files": [], "png": None, "fnt": None, "json": None,
                    "glyph_count": len(chars), "atlas_size": [lay["atlas_w"], lay["atlas_h"]], "scale": scale,
                    "line_height": lay["line_height"], "size": lay["size"], "mono": mono,
                    "charset": charset, "kerning_pairs": len(kernings)}
    if "png" in formats or "fnt" in formats:
        path = os.path.join(out_dir, image_name)
        _fsio.save_image(path, Image.fromarray(atlas, "RGBA"), format="PNG")
        result["png"] = path
        result["files"].append(path)
    if "fnt" in formats:
        path = os.path.join(out_dir, f"{name}.fnt")
        _fsio.write_text(path, _fnt_text(name, image_name, lay, chars, kernings))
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
            "charset": charset,
            "accent_h": ACCENT_H * scale,
            "chars": chars,
            "kernings": [list(k) for k in kernings],
        }
        path = os.path.join(out_dir, f"{name}_font.json")
        _fsio.write_text(path, json.dumps(meta, indent=2, ensure_ascii=True) + "\n")
        result["json"] = path
        result["files"].append(path)
    return result


__all__ = [
    "ACCENT_H",
    "ADVANCE",
    "CAP_HEIGHT",
    "DEFAULT_COLOR",
    "DESCENT",
    "FONT_CHARSETS",
    "FONT_EXPORT_FORMATS",
    "GLYPHS",
    "GLYPHS_ABOVE",
    "KERNING",
    "GLYPH_H",
    "GLYPH_W",
    "LEADING",
    "LINE_HEIGHT",
    "MONO_GLYPHS",
    "draw_text",
    "export_font",
    "glyph_advance",
    "glyph_width",
    "kerning",
    "line_width",
    "render_text",
    "text_height",
    "text_mask",
    "text_top",
    "text_width",
]
