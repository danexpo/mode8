"""mode8.autotile: Blob autotile sheets (16-tile & 47-tile) from one seamless base tile.

Given a seamless interior tile (a PNG, or any `mode8.tile` kind such as `brick`), synthesize every
neighbour configuration of a terrain:

  * `blob16`: 4-bit cardinal mask (N=1, E=2, S=4, W=8), 16 tiles on a 4x4 sheet,
  * `blob47`: 8-bit mask (N=1, NE=2, E=4, SE=8, S=16, SW=32, W=64, NW=128) reduced to the classic
    47 unique tiles (a corner only counts when both adjacent sides are present), 8x6 sheet,

with a crisp 1px `#000000` outer outline on exposed edges, bevel highlights on exposed top/left
edges, shadow rims on exposed bottom/right edges and mid-tone accents in inner corners. Only the
locked palette (or the base tile's own colors) plus the outline black is ever used, alpha is binary.

Exports a JSON bitmask map, a Godot 4 `TileSet` `.tres` with terrain peering bits, and a Tiled
`.tsx` tileset with a Wang set, and lints the base tile for seamless left/right & top/bottom tiling.
"""
from __future__ import annotations

import os
import xml.sax.saxutils as xml_escape

import numpy as np
from PIL import Image

from .errors import InputError, validate_output_name
from .limits import MAX_CANVAS_SIDE, check_size
from . import _fsio
from . import __version__
from .lint import fix_sprite_image, lint_image
from .pixelize import load_palette, resolve_palette

LAYOUTS = ("blob16", "blob47")
AUTOTILE_FORMATS = ("godot", "tiled")

# Bit values, clockwise from north.
N, NE, E, SE, S, SW, W, NW = 1, 2, 4, 8, 16, 32, 64, 128
BLOB16_BITS = {"n": 1, "e": 2, "s": 4, "w": 8}
BLOB47_BITS = {"n": N, "ne": NE, "e": E, "se": SE, "s": S, "sw": SW, "w": W, "nw": NW}
DIRS = ("n", "ne", "e", "se", "s", "sw", "w", "nw")
DIR_OFFSETS = {"n": (0, -1), "ne": (1, -1), "e": (1, 0), "se": (1, 1), "s": (0, 1), "sw": (-1, 1), "w": (-1, 0), "nw": (-1, -1)}
# Corners are only meaningful when both adjacent sides are present.
CORNER_SIDES = {"ne": ("n", "e"), "se": ("s", "e"), "sw": ("s", "w"), "nw": ("n", "w")}

GODOT_PEERING = {
    "n": "top_side",
    "ne": "top_right_corner",
    "e": "right_side",
    "se": "bottom_right_corner",
    "s": "bottom_side",
    "sw": "bottom_left_corner",
    "w": "left_side",
    "nw": "top_left_corner",
}
# Tiled wangid order: top, top-right, right, bottom-right, bottom, bottom-left, left, top-left.
TILED_WANG_ORDER = ("n", "ne", "e", "se", "s", "sw", "w", "nw")

SHEET_GRID = {"blob16": (4, 4), "blob47": (8, 6)}

RGB = tuple[int, int, int]
BLACK: RGB = (0, 0, 0)


def _lum(c: RGB) -> float:
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


# --------------------------------------------------------------------------------------------
# Bitmasks
# --------------------------------------------------------------------------------------------


def blob47_masks() -> list[int]:
    """The 47 canonical 8-bit blob masks (corner bits only set when both adjacent sides are)."""
    out = []
    for m in range(256):
        ok = True
        for corner, (a, b) in CORNER_SIDES.items():
            if m & BLOB47_BITS[corner] and not (m & BLOB47_BITS[a] and m & BLOB47_BITS[b]):
                ok = False
                break
        if ok:
            out.append(m)
    return out


def canonical_blob47(mask: int) -> int:
    """Drop corner bits whose adjacent sides are not both set (maps any 8-bit mask to the 47 set)."""
    for corner, (a, b) in CORNER_SIDES.items():
        if not (mask & BLOB47_BITS[a] and mask & BLOB47_BITS[b]):
            mask &= ~BLOB47_BITS[corner]
    return mask & 0xFF


def _neighbors(mask: int, layout: str) -> dict[str, bool]:
    """Which of the 8 neighbours are the same terrain for a tile mask in `layout`."""
    if layout == "blob16":
        sides = {d: bool(mask & BLOB16_BITS[d]) for d in ("n", "e", "s", "w")}
        out = dict(sides)
        # A 16-tile set has no inner corners: diagonals are filled whenever both sides are.
        for corner, (a, b) in CORNER_SIDES.items():
            out[corner] = sides[a] and sides[b]
        return {d: out[d] for d in DIRS}
    return {d: bool(mask & BLOB47_BITS[d]) for d in DIRS}


def layout_masks(layout: str) -> list[int]:
    if layout == "blob16":
        return list(range(16))
    if layout == "blob47":
        return blob47_masks()
    raise InputError(f"unknown autotile layout '{layout}'; choose from {', '.join(LAYOUTS)}")


# --------------------------------------------------------------------------------------------
# Colors
# --------------------------------------------------------------------------------------------


def _resolve_palette_path(palette_path: str | None) -> str | None:
    if palette_path is None:
        return None
    return resolve_palette(palette_path)


def _shade_colors(base: np.ndarray, palette_path: str | None) -> dict[str, RGB]:
    """Pick outline / highlight / shadow / accent colors for the bevel.

    Shades come from the base tile's own (already palette-snapped) colors so the bevel keeps the
    material's hue; a palette only tops them up when the tile has fewer than three usable colors.
    Pure black is reserved for the outer outline.
    """
    rgb = base[..., :3][base[..., 3] >= 128]
    own = {tuple(int(v) for v in c) for c in np.unique(rgb.reshape(-1, 3), axis=0)} if len(rgb) else set()
    usable = sorted({c for c in own if c != BLACK}, key=_lum)
    if len(usable) < 3 and palette_path is not None:
        extra = [tuple(int(v) for v in c) for c in load_palette(palette_path)]
        usable = sorted(set(usable) | {c for c in extra if c != BLACK}, key=_lum)
    if not usable:
        if palette_path is not None:
            raise InputError("palette has no non-black colors to shade with")
        usable = sorted(own, key=_lum) or [(128, 128, 128)]
    n = len(usable)
    return {
        "outline": BLACK,
        "highlight": usable[-1],
        "highlight2": usable[max(0, n - 2)],
        "shadow": usable[0],
        "shadow2": usable[min(n - 1, 1)],
        "accent": usable[n // 2],
    }


# --------------------------------------------------------------------------------------------
# Synthesis
# --------------------------------------------------------------------------------------------


def _prepare_base(base_tile: Image.Image, palette_path: str | None) -> np.ndarray:
    im, _ = fix_sprite_image(base_tile.convert("RGBA"), palette=palette_path, remove_stray=False)
    return np.array(im)


def _render_tile(base: np.ndarray, neigh: dict[str, bool], colors: dict[str, RGB], border_px: int, outline: bool) -> np.ndarray:
    """Shade one tile: Chebyshev distance to the nearest empty neighbour cell decides the band."""
    h, w = base.shape[:2]
    solid = np.zeros((3 * h, 3 * w), dtype=bool)
    solid[h : 2 * h, w : 2 * w] = True
    for d, (dx, dy) in DIR_OFFSETS.items():
        if neigh[d]:
            solid[(1 + dy) * h : (2 + dy) * h, (1 + dx) * w : (2 + dx) * w] = True
    empty = ~solid

    reach = border_px + (1 if outline else 0)
    big = reach + 1
    depth = np.full((h, w), big, dtype=np.int64)
    side = np.zeros((h, w), dtype=np.int64)  # sum of (dx + dy) over the nearest empty cells
    for r in range(1, reach + 1):
        ring_hit = np.zeros((h, w), dtype=bool)
        ring_sum = np.zeros((h, w), dtype=np.int64)
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                if max(abs(dx), abs(dy)) != r:
                    continue
                hit = empty[h + dy : 2 * h + dy, w + dx : 2 * w + dx]
                ring_hit |= hit
                ring_sum += hit * (dx + dy)
        new = ring_hit & (depth == big)
        depth[new] = r
        side[new] = ring_sum[new]

    out = base.copy()
    opaque = out[..., 3] >= 128

    def paint(mask: np.ndarray, col: RGB) -> None:
        m = mask & opaque
        out[m, :3] = col
        out[m, 3] = 255

    band = depth - (1 if outline else 0)  # 1 = first bevel row
    in_bevel = (band >= 1) & (depth <= reach)
    hi, lo, mid = side < 0, side > 0, side == 0
    paint(in_bevel & hi & (band == 1), colors["highlight"])
    paint(in_bevel & hi & (band > 1), colors["highlight2"])
    paint(in_bevel & lo & (band == 1), colors["shadow"])
    paint(in_bevel & lo & (band > 1), colors["shadow2"])
    paint(in_bevel & mid, colors["accent"])
    if outline:
        paint(depth == 1, colors["outline"])
    out[~opaque] = 0
    return out


def generate_autotile(
    base_tile: Image.Image,
    palette_path: str | None = None,
    layout: str = "blob16",
    border_px: int = 2,
    outline: bool = True,
) -> tuple[Image.Image, dict]:
    """Build a blob autotile sheet from a seamless base tile; returns `(sheet, metadata)`.

    `layout="blob16"` emits 16 tiles (4x4 sheet, tile index == 4-bit mask N=1/E=2/S=4/W=8);
    `layout="blob47"` emits the 47 unique 8-bit blob tiles sorted by mask on an 8x6 sheet (the
    last cell stays empty). `border_px` is the bevel width inside the 1px `#000000` outline
    (disable the outline with `outline=False`). With `palette_path` the base tile is snapped to the
    palette and every shade comes from it; otherwise shades come from the base tile's own colors.
    Metadata lists each tile's mask, atlas cell, neighbour flags, Godot peering bits and Tiled wangid.
    """
    if layout not in LAYOUTS:
        raise InputError(f"unknown autotile layout '{layout}'; choose from {', '.join(LAYOUTS)}")
    if border_px < 0:
        raise InputError("border_px must be >= 0")
    check_size(base_tile.size, "source", MAX_CANVAS_SIDE)  # the base tile's side (mode8.limits)
    pal_path = _resolve_palette_path(palette_path)
    base = _prepare_base(base_tile, pal_path)
    th, tw = base.shape[:2]
    if border_px + 1 > min(tw, th) // 2:
        raise InputError(f"border_px={border_px} is too wide for a {tw}x{th} tile")
    colors = _shade_colors(base, pal_path)

    cols, rows = SHEET_GRID[layout]
    masks = layout_masks(layout)
    sheet = np.zeros((rows * th, cols * tw, 4), dtype=np.uint8)
    tiles: list[dict] = []
    for i, mask in enumerate(masks):
        c, r = i % cols, i // cols
        neigh = _neighbors(mask, layout)
        sheet[r * th : (r + 1) * th, c * tw : (c + 1) * tw] = _render_tile(base, neigh, colors, border_px, outline)
        if layout == "blob16":
            peering = [GODOT_PEERING[d] for d in ("n", "e", "s", "w") if neigh[d]]
            wangid = [1 if (neigh[d] and d in ("n", "e", "s", "w")) else 0 for d in TILED_WANG_ORDER]
        else:
            peering = [GODOT_PEERING[d] for d in DIRS if neigh[d]]
            wangid = [1 if neigh[d] else 0 for d in TILED_WANG_ORDER]
        tiles.append({
            "id": r * cols + c,
            "index": i,
            "mask": mask,
            "atlas": [c, r],
            "rect": [c * tw, r * th, tw, th],
            "neighbors": neigh,
            "godot_peering": peering,
            "wangid": wangid,
        })

    meta = {
        "app": "mode8",
        "version": __version__,
        "layout": layout,
        "tile_size": [tw, th],
        "columns": cols,
        "rows": rows,
        "tile_count": len(tiles),
        "sheet_size": [cols * tw, rows * th],
        "bits": BLOB16_BITS if layout == "blob16" else BLOB47_BITS,
        "border_px": border_px,
        "outline": outline,
        "palette": pal_path,
        "colors": {k: "#%02x%02x%02x" % v for k, v in colors.items()},
        "mask_to_tile": {str(t["mask"]): t["atlas"] for t in tiles},
        "tiles": tiles,
    }
    return Image.fromarray(sheet), meta


# --------------------------------------------------------------------------------------------
# Seam lint
# --------------------------------------------------------------------------------------------


def _col_diff(a: np.ndarray, b: np.ndarray) -> float:
    """Mean per-pixel RGB contrast between two pixel lines (transparent pixels count as black + alpha)."""
    rgb_a = a[..., :3].astype(np.float64) * (a[..., 3:4] >= 128)
    rgb_b = b[..., :3].astype(np.float64) * (b[..., 3:4] >= 128)
    rgb = np.abs(rgb_a - rgb_b).mean(axis=-1)
    alpha = np.abs((a[..., 3] >= 128).astype(np.float64) - (b[..., 3] >= 128)) * 255.0
    return float(np.maximum(rgb, alpha).mean())


def _best_transition_match(lines: list[np.ndarray]) -> float:
    """How closely the wrap-around pair (last, first) repeats an interior adjacent pair.

    Interior pairs may be cyclically shifted along the seam so offset patterns such as a
    running-bond brick course still match. Returns the smallest mean contrast found.
    """
    last, first = lines[-1], lines[0]
    best = float("inf")
    for i in range(len(lines) - 1):
        a, b = lines[i], lines[i + 1]
        for s in range(len(a)):
            score = 0.5 * (_col_diff(np.roll(a, s, axis=0), last) + _col_diff(np.roll(b, s, axis=0), first))
            if score < best:
                best = score
                if best == 0.0:
                    return 0.0
    return best


def _axis_report(arr: np.ndarray, axis: str, max_edge_diff: float, max_ratio: float) -> dict:
    lines = [arr[:, x] for x in range(arr.shape[1])] if axis == "horizontal" else [arr[y] for y in range(arr.shape[0])]
    interior = [_col_diff(lines[i], lines[i + 1]) for i in range(len(lines) - 1)]
    seam = _col_diff(lines[-1], lines[0])
    mean_i = float(np.mean(interior)) if interior else 0.0
    max_i = float(np.max(interior)) if interior else 0.0
    ratio = seam / max(mean_i, 1.0)
    match = 0.0 if seam <= max_edge_diff else _best_transition_match(lines)
    ok = seam <= max_edge_diff or ratio <= max_ratio or match <= max_edge_diff / 3.0
    return {
        "seam_diff": round(seam, 3),
        "interior_mean": round(mean_i, 3),
        "interior_max": round(max_i, 3),
        "ratio": round(ratio, 3),
        "transition_match": round(match, 3),
        "pass": bool(ok),
    }


def lint_tile_seams(tile_im: Image.Image, max_edge_diff: float = 45.0, max_ratio: float = 3.0) -> dict:
    """Verify that a tile repeats seamlessly left<->right and top<->bottom.

    For each axis the wrap-around seam contrast (mean per-pixel RGB difference between the last
    and first column/row) is compared with the tile's own interior contrast. A seam passes when
    it is at most `max_edge_diff`, when it is no more than `max_ratio` times the mean interior
    contrast between adjacent columns/rows (busy textures), or when the wrap-around pair of lines
    repeats a transition already inside the tile (up to a cyclic shift along the seam, e.g. the
    mortar course of a running-bond brick). Smooth or flat images with a hard jump at the border
    (a half-red / half-blue tile) fail.
    """
    arr = np.asarray(tile_im.convert("RGBA"))
    h, w = arr.shape[:2]
    errors: list[dict] = []
    metrics: dict = {}
    if w < 2 or h < 2:
        errors.append({"rule": "size", "msg": f"tile {w}x{h} is too small to lint seams"})
        return {"size": [w, h], "pass": False, "errors": errors, "warnings": [], "metrics": metrics}
    for axis, rule, label in (("horizontal", "seam_horizontal", "left<->right"), ("vertical", "seam_vertical", "top<->bottom")):
        rep = _axis_report(arr, axis, max_edge_diff, max_ratio)
        metrics[axis] = rep
        if not rep["pass"]:
            errors.append({
                "rule": rule,
                "msg": (
                    f"{label} seam contrast {rep['seam_diff']:.1f} exceeds {max_edge_diff:.1f} and is "
                    f"{rep['ratio']:.1f}x the interior mean {rep['interior_mean']:.1f} (limit {max_ratio:.1f}x): tile does not repeat seamlessly"
                ),
            })
    return {
        "size": [w, h],
        "pass": not errors,
        "errors": errors,
        "warnings": [],
        "metrics": metrics,
        "thresholds": {"max_edge_diff": max_edge_diff, "max_ratio": max_ratio},
    }


# --------------------------------------------------------------------------------------------
# Engine exports
# --------------------------------------------------------------------------------------------


def _gd_str(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def build_godot_tileset(atlas_res_path: str, autotile_meta: dict, terrain_name: str = "terrain") -> str:
    """Return the text of a Godot 4 `TileSet` `.tres` with one terrain and per-tile peering bits.

    `blob16` sheets use terrain mode `Match Sides` (2); `blob47` sheets use `Match Corners and
    Sides` (0). Paint with the terrain in the TileMapLayer editor to autotile.
    """
    tw, th = (int(v) for v in autotile_meta["tile_size"])
    layout = autotile_meta.get("layout", "blob16")
    mode = 2 if layout == "blob16" else 0
    lines = [
        '[gd_resource type="TileSet" load_steps=3 format=3]',
        "",
        f'[ext_resource type="Texture2D" path="{_gd_str(atlas_res_path)}" id="1_atlas"]',
        "",
        '[sub_resource type="TileSetAtlasSource" id="TileSetAtlasSource_autotile"]',
        'texture = ExtResource("1_atlas")',
        f"texture_region_size = Vector2i({tw}, {th})",
    ]
    for t in autotile_meta["tiles"]:
        c, r = (int(v) for v in t["atlas"])
        key = f"{c}:{r}/0"
        lines.append(f"{key} = 0")
        lines.append(f"{key}/terrain_set = 0")
        lines.append(f"{key}/terrain = 0")
        for bit in t.get("godot_peering", []):
            lines.append(f"{key}/terrains_peering_bit/{bit} = 0")
    lines += [
        "",
        "[resource]",
        f"tile_size = Vector2i({tw}, {th})",
        "terrain_set_0/mode = %d" % mode,
        f'terrain_set_0/terrain_0/name = "{_gd_str(terrain_name)}"',
        "terrain_set_0/terrain_0/color = Color(0.25, 0.45, 0.85, 1)",
        'sources/0 = SubResource("TileSetAtlasSource_autotile")',
        "",
    ]
    return "\n".join(lines)


def build_tiled_tsx(atlas_filename: str, autotile_meta: dict, name: str = "tileset") -> str:
    """Return the XML text of a Tiled `.tsx` tileset with a single-color Wang set for the sheet.

    `blob16` sheets get an `edge` Wang set, `blob47` sheets a `mixed` (corners + edges) set.
    """
    tw, th = (int(v) for v in autotile_meta["tile_size"])
    cols, rows = int(autotile_meta["columns"]), int(autotile_meta["rows"])
    layout = autotile_meta.get("layout", "blob16")
    wtype = "edge" if layout == "blob16" else "mixed"
    q = xml_escape.quoteattr
    center = next((t["id"] for t in autotile_meta["tiles"] if all(t["wangid"][i] for i in range(0, 8, 1 if wtype == "mixed" else 2))), -1)
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<tileset version="1.10" tiledversion="1.10.2" name={q(name)} tilewidth="{tw}" tileheight="{th}" '
        f'tilecount="{cols * rows}" columns="{cols}">',
        f' <image source={q(atlas_filename)} width="{cols * tw}" height="{rows * th}"/>',
        " <wangsets>",
        f'  <wangset name={q(name)} type="{wtype}" tile="{center}">',
        f'   <wangcolor name={q(name)} color="#4073d9" tile="{center}" probability="1"/>',
    ]
    for t in autotile_meta["tiles"]:
        out.append(f'   <wangtile tileid="{int(t["id"])}" wangid="{",".join(str(int(v)) for v in t["wangid"])}"/>')
    out += ["  </wangset>", " </wangsets>", "</tileset>", ""]
    return "\n".join(out)


def _load_base(base_tile_or_kind: str, palette_path: str | None) -> tuple[Image.Image, str]:
    if os.path.isfile(base_tile_or_kind):
        with Image.open(base_tile_or_kind) as im:
            return im.convert("RGBA"), "file"
    from .tile import TILE_KINDS, generate_tile_image

    if base_tile_or_kind in TILE_KINDS:
        im, _, _ = generate_tile_image(base_tile_or_kind, palette_path)
        return im, "kind"
    raise InputError(
        f"{base_tile_or_kind!r} is neither an existing tile PNG nor a tile kind ({', '.join(TILE_KINDS)})"
    )


def export_autotile(
    base_tile_or_kind: str,
    out_dir: str,
    name: str = "terrain",
    palette_path: str | None = None,
    layout: str = "blob16",
    formats: list[str] | None = None,
    godot_res_prefix: str = "res://assets",
    border_px: int = 2,
) -> dict:
    """Generate an autotile sheet + JSON (+ Godot `TileSet.tres` / Tiled `.tsx`) and return a report.

    `base_tile_or_kind` is a tile PNG path or a `mode8.tile` kind (e.g. `brick`). Writes
    `<name>_base.png`, `<name>_autotile.png`, `<name>_autotile.json`, and per `formats` (default:
    both) `<name>.tres` (`godot`, referencing `<godot_res_prefix>/<name>_autotile.png`) and
    `<name>.tsx` (`tiled`). The base tile's seam lint and the sheet's pixel lint are reported.
    """
    validate_output_name(name, "autotile name")
    if formats is not None and not list(formats):
        raise InputError(f"no autotile formats given; omit formats for the default or choose from "
                         f"{', '.join(AUTOTILE_FORMATS)}")
    formats = list(dict.fromkeys(formats)) if formats else list(AUTOTILE_FORMATS)
    unknown = [f for f in formats if f not in AUTOTILE_FORMATS]
    if unknown:
        raise InputError(f"unknown autotile format(s) {', '.join(unknown)}; choose from {', '.join(AUTOTILE_FORMATS)}")
    pal_path = _resolve_palette_path(palette_path)
    base, source = _load_base(base_tile_or_kind, pal_path)
    sheet, meta = generate_autotile(base, pal_path, layout=layout, border_px=border_px)

    os.makedirs(out_dir, exist_ok=True)
    files: list[str] = []
    base_png = os.path.join(out_dir, f"{name}_base.png")
    base.save(base_png)
    sheet_name = f"{name}_autotile.png"
    sheet_png = os.path.join(out_dir, sheet_name)
    sheet.save(sheet_png)
    meta["image"] = sheet_name
    meta_json = os.path.join(out_dir, f"{name}_autotile.json")
    _fsio.write_json(meta_json, meta)
    files += [base_png, sheet_png, meta_json]

    result: dict = {
        "name": name,
        "source": base_tile_or_kind,
        "source_type": source,
        "out_dir": out_dir,
        "layout": layout,
        "formats": formats,
        "tile_size": meta["tile_size"],
        "tile_count": meta["tile_count"],
        "sheet": {"image": sheet_png, "json": meta_json, "size": meta["sheet_size"], "columns": meta["columns"], "rows": meta["rows"]},
        "palette": pal_path,
    }
    if "godot" in formats:
        res_path = f"{godot_res_prefix.rstrip('/')}/{sheet_name}"
        tres = os.path.join(out_dir, f"{name}.tres")
        _fsio.write_text(tres, build_godot_tileset(res_path, meta, terrain_name=name))
        files.append(tres)
        result["godot"] = {"tres": tres, "atlas_res_path": res_path}
    if "tiled" in formats:
        tsx = os.path.join(out_dir, f"{name}.tsx")
        _fsio.write_text(tsx, build_tiled_tsx(sheet_name, meta, name=name))
        files.append(tsx)
        result["tiled"] = {"tsx": tsx, "image": sheet_name}

    seams = lint_tile_seams(base)
    sheet_lint = lint_image(sheet, palette=pal_path, file_label=sheet_png)
    alpha_ok = not any(e["rule"] == "alpha" for e in sheet_lint["errors"])
    palette_ok = not any(e["rule"] == "palette" for e in sheet_lint["errors"])
    result["seam_lint"] = seams
    result["sheet_lint"] = {"binary_alpha": alpha_ok, "palette_locked": palette_ok, "errors": sheet_lint["errors"], "metrics": sheet_lint["metrics"]}
    result["pass"] = bool(seams["pass"] and alpha_ok and palette_ok)
    result["files"] = files
    return result


__all__ = [
    "LAYOUTS",
    "blob47_masks",
    "canonical_blob47",
    "generate_autotile",
    "lint_tile_seams",
    "build_godot_tileset",
    "build_tiled_tsx",
    "export_autotile",
]
