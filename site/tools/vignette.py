"""The terrain vignette: a small top-down map laid out from Mode 8 tiles, the way a TileMap does it.

Nothing is drawn here. `paint()` only places files the CLI wrote on a 16 px grid:

  * the base terrain's interchangeable variants (`mode8 tile grass --variants 3`), scattered;
  * for every other terrain the blob-47 sheet of `mode8 autotile <kind> --layout blob47`: each cell
    looks at its eight neighbours and takes the tile `mask_to_tile` names, so shores, path edges
    and corners are the exported transition pieces;
  * props (`mode8 tile tree|signpost|chest|crate`), pasted whole with their feet on a cell.

The layout is the `MAP` below: edit it, never the picture. `paint_sample()` lays one terrain's edge
set out on the small `SAMPLE` map the same way, so the site can show an edge set in use instead of
its raw 47-tile sheet. Used by make_showcase.py.
"""
from __future__ import annotations

import json
import zlib
from pathlib import Path

from PIL import Image

TILE = 16
BASE = "grass"
LEGEND = {"d": "dirt", "w": "water", "c": "cobble"}       # every other cell is the base terrain
MAP = [
    "..........dd........",
    "..........dd........",
    "...wwww...dd........",
    "..wwwwww..dd..cccccc",
    "..wwwwwww.dd..cccccc",
    "..wwwwwww.ddddcccccc",
    "...wwwwww.ddddcccccc",
    "....wwww..dd..cccccc",
    "..........dd........",
    "....dddddddd........",
    "....dddddddd........",
    "....dd..............",
]
# (kind, x of the prop's centre, y of its bottom row), in map pixels; back to front
PROPS = [
    ("tree", 22, 30), ("tree", 196, 28), ("tree", 300, 36), ("tree", 228, 180),
    ("signpost", 150, 142), ("tree", 30, 172), ("tree", 292, 170),
    ("chest", 272, 86), ("crate", 242, 116), ("crate", 258, 122),
]
SIZE = (len(MAP[0]) * TILE, len(MAP) * TILE)
# one terrain on another: an outer corner at every turn, one inner corner, straight runs on all four sides
SAMPLE = [
    ".....",
    ".xxx.",
    ".xx..",
    ".....",
]
SAMPLE_UNDER = {"grass": "dirt"}                          # what lies under each terrain's sample; default: BASE


def kinds() -> list[str]:
    return [BASE, *LEGEND.values()]


def prop_kinds() -> list[str]:
    return sorted({kind for kind, _, _ in PROPS})


def _pick(x: int, y: int, n: int) -> int:
    """A fixed, scattered choice among n variants for cell (x, y)."""
    return zlib.crc32(f"{x},{y}".encode()) % n


def _blob_cell(doc: dict, same) -> list:
    """The sheet cells that may stand at a position: `same(dx, dy)` says which neighbours are the
    same terrain; the answer is the blob-47 tile for that mask, plus its interior variants."""
    b = doc["bits"]
    n, e, s, w = same(0, -1), same(1, 0), same(0, 1), same(-1, 0)
    mask = (b["n"] if n else 0) | (b["e"] if e else 0) | (b["s"] if s else 0) | (b["w"] if w else 0)
    if n and e and same(1, -1):
        mask |= b["ne"]
    if s and e and same(1, 1):
        mask |= b["se"]
    if s and w and same(-1, 1):
        mask |= b["sw"]
    if n and w and same(-1, -1):
        mask |= b["nw"]
    cells = [doc["mask_to_tile"][str(mask)]]
    if mask == 255:                                     # interior: the sheet's interchangeable fills
        cells += [v["atlas"] for v in doc.get("variants", []) if "atlas" in v]
    return cells


def paint_sample(folder: Path, kind: str, under: list[Path]) -> Image.Image:
    """One terrain's edge set in use: `SAMPLE` laid out from the blob-47 sheet in `folder` (what
    `mode8 autotile --name <kind>` wrote) over the `under` tiles (another terrain's variants)."""
    rows, cols = len(SAMPLE), len(SAMPLE[0])
    doc = json.loads((folder / f"{kind}_autotile.json").read_text())
    sheet = Image.open(folder / doc["image"]).convert("RGBA")
    bases = [Image.open(p).convert("RGBA") for p in under]
    out = Image.new("RGBA", (cols * TILE, rows * TILE), (0, 0, 0, 0))
    for y in range(rows):
        for x in range(cols):
            out.paste(bases[_pick(x, y, len(bases))], (x * TILE, y * TILE))
            if SAMPLE[y][x] != "x":
                continue
            same = lambda dx, dy: 0 <= y + dy < rows and 0 <= x + dx < cols and SAMPLE[y + dy][x + dx] == "x"  # noqa: E731
            cells = _blob_cell(doc, same)
            cx, cy = cells[_pick(x, y, len(cells))]
            out.alpha_composite(sheet.crop((cx * TILE, cy * TILE, (cx + 1) * TILE, (cy + 1) * TILE)), (x * TILE, y * TILE))
    return out


def paint(base_variants: list[Path], autotiles: dict[str, Path], props: dict[str, Path]) -> Image.Image:
    """Lay the map out. `autotiles[kind]` is the directory `mode8 autotile --name <kind>` wrote."""
    rows, cols = len(MAP), len(MAP[0])
    out = Image.new("RGBA", SIZE, (0, 0, 0, 0))
    bases = [Image.open(p).convert("RGBA") for p in base_variants]
    sheets = {}
    for kind, folder in autotiles.items():
        doc = json.loads((folder / f"{kind}_autotile.json").read_text())
        sheets[kind] = (Image.open(folder / doc["image"]).convert("RGBA"), doc)

    def at(x: int, y: int) -> str:                      # the map continues past its border
        return MAP[min(max(y, 0), rows - 1)][min(max(x, 0), cols - 1)]

    for y in range(rows):
        for x in range(cols):
            ch = MAP[y][x]
            if ch not in LEGEND:
                out.paste(bases[_pick(x, y, len(bases))], (x * TILE, y * TILE))
                continue
            sheet, doc = sheets[LEGEND[ch]]
            cells = _blob_cell(doc, lambda dx, dy: at(x + dx, y + dy) == ch)
            cx, cy = cells[_pick(x, y, len(cells))]
            out.paste(sheet.crop((cx * TILE, cy * TILE, (cx + 1) * TILE, (cy + 1) * TILE)), (x * TILE, y * TILE))
    for kind, cx, bottom in PROPS:
        im = Image.open(props[kind]).convert("RGBA")
        out.alpha_composite(im, (cx - im.width // 2, bottom - im.height))
    return out
