"""mode8.autotile: Blob autotile sheets (16-tile & 47-tile) from one seamless base tile.

Given a seamless interior tile (a PNG, or any `mode8.tile` kind such as `grass` or `brick`), synthesize
every neighbour configuration of a terrain:

  * `blob16`: 4-bit cardinal mask (N=1, E=2, S=4, W=8), 16 tiles on a 4x4 sheet,
  * `blob47`: 8-bit mask (N=1, NE=2, E=4, SE=8, S=16, SW=32, W=64, NW=128) reduced to the classic
    47 unique tiles (a corner only counts when both adjacent sides are present), 8x6 sheet.

Edges are drawn per terrain: organic terrains (grass, dirt, water, ground) get a wobbling edge, grass
gets blade tips; masonry (brick, cobble, panels) gets a straight lip with a chipped highlight. The
contour is the terrain's own darkest color (``outline_color="black"`` restores a ``#000000`` line),
exposed top/left edges catch the light and bottom/right edges fall into shadow, outer corners are
rounded and inner corners get their own notch. ``view="side"`` draws platformer terrain: a grass lip
with blade tips on exposed tops, earth sides and a dark underside. Only the locked palette (or the base
tile's own colors) is used, alpha is binary.

Exports a JSON bitmask map, a Godot 4 `TileSet` `.tres` (terrain peering bits, a physics layer with a
collision polygon per tile, optional light occluders; texture path relative to the `.tres` by default)
and a Tiled `.tsx` tileset with a Wang set, and lints the base tile for seamless left/right &
top/bottom tiling.
"""
from __future__ import annotations

import functools
import os
import xml.sax.saxutils as xml_escape

import numpy as np
from PIL import Image

from .errors import AssetExistsError, InputError, validate_output_name
from .godot_paths import check_ref, ext_resource, godot_ref, normalize_prefix
from .limits import MAX_CANVAS_SIDE, check_size
from . import _fsio
from . import __version__
from .lint import fix_sprite_image, lint_image
from .pixelize import load_palette, resolve_palette
from .ramps import oklab, ramp as _material_ramp

LAYOUTS = ("blob16", "blob47")
AUTOTILE_FORMATS = ("godot", "tiled")
EDGE_STYLES = ("auto", "organic", "masonry", "plain", "grass", "dirt", "water", "curb")
VIEWS = ("top", "side")
OUTLINE_COLORS = ("dark", "black")
# Material and edge style of each `mode8.tile` terrain kind (`auto` style resolves through this).
KIND_STYLE = {
    "grass": ("foliage", "grass"), "dirt": ("earth", "dirt"), "water": ("water", "water"),
    "ground_top": ("earth", "organic"), "ground_fill": ("earth", "organic"),
    "cobble": ("stone", "curb"), "brick": ("brick", "masonry"), "scifi_panel": ("tech", "masonry"),
    "wall_back": ("stone", "masonry"),
}
# `<name>_autotile.json` identity, as in the UI-kit / font manifests: `format_version` versions this
# file format, `mode8_version` the app (the legacy `app` / `version` keys are kept for compatibility).
AUTOTILE_MANIFEST_VERSION = 2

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
    raise InputError(f"unknown autotile layout '{layout}'; choose from {', '.join(LAYOUTS)}", param="layout")


# --------------------------------------------------------------------------------------------
# Colors
# --------------------------------------------------------------------------------------------


def _resolve_palette_path(palette_path: str | None) -> str | None:
    if palette_path is None:
        return None
    return resolve_palette(palette_path)


def palette_label(palette_path) -> str | None:
    """The palette's name for manifests (bundled name or file stem), never an absolute path."""
    if palette_path is None:
        return None
    return os.path.splitext(os.path.basename(os.fspath(palette_path)))[0]


def _sorted_by_lightness(cols: list[RGB]) -> list[RGB]:
    if not cols:
        return []
    L = oklab(np.array(cols, dtype=float))[:, 0]
    return [cols[i] for i in np.argsort(L, kind="stable")]


def _shade_colors(base: np.ndarray, palette_path: str | None, material: str | None = None,
                  outline_color: str = "dark", lip: bool = False) -> dict[str, RGB]:
    """Pick contour / highlight / shadow / accent colors (and the grass lip ramp) for the edges.

    Tones come from the base tile's own major colors (each covering at least 3% of it, so a small
    accent such as a status light never becomes the rim), restricted to the material's ramp when the
    terrain kind is known, so the edges keep the material's hue. A palette only tops them up when the
    tile has fewer than three usable colors. The contour is the darkest tone (``#000000`` with
    ``outline_color="black"``).
    """
    rgb = base[..., :3][base[..., 3] >= 128].reshape(-1, 3)
    counts: dict[RGB, int] = {}
    if len(rgb):
        uniq, cnt = np.unique(rgb, axis=0, return_counts=True)
        counts = {tuple(int(v) for v in u): int(c) for u, c in zip(uniq, cnt) if tuple(int(v) for v in u) != BLACK}
    total = max(1, sum(counts.values()))
    major = [c for c, n in counts.items() if n >= 0.03 * total] or list(counts)
    if material is not None and major:
        ramp_cols = set(_material_ramp(palette_path, material, 5))
        on_ramp = [c for c in major if c in ramp_cols]
        if len(on_ramp) >= 3:
            major = on_ramp
    usable = _sorted_by_lightness(major)
    if len(usable) < 3:  # too few major colors: the tile's minor ones, then its material's ramp
        usable = _sorted_by_lightness(list(dict.fromkeys(usable + list(counts))))
    if len(usable) < 3 and material is not None:
        usable = _sorted_by_lightness(list(dict.fromkeys(usable + list(_material_ramp(palette_path, material, 5)))))
    if len(usable) < 3 and palette_path is not None:
        extra = [tuple(int(v) for v in c) for c in load_palette(palette_path)]
        usable = _sorted_by_lightness(list(dict.fromkeys(usable + [c for c in extra if c != BLACK])))
    if not usable:
        if palette_path is not None:
            raise InputError("palette has no non-black colors to shade with", param="palette")
        usable = [(128, 128, 128)]
    n = len(usable)
    if outline_color == "black":
        contour, rest = BLACK, usable
    else:
        contour, rest = usable[0], (usable[1:] if n > 2 else usable)
    m = len(rest)
    colors = {
        "outline": contour,
        "shadow": rest[0],
        "shadow2": rest[min(m - 1, 1)] if m > 3 else rest[0],
        "accent": rest[m // 2],
        "highlight2": rest[max(0, m - 2)],
        "highlight": rest[-1],
    }
    if lip:
        leaf = _material_ramp(palette_path, "foliage", 5)
        for i, c in enumerate(leaf):
            colors[f"lip{i}"] = c
    return colors


# --------------------------------------------------------------------------------------------
# Synthesis
# --------------------------------------------------------------------------------------------


def _prepare_base(base_tile: Image.Image, palette_path: str | None) -> np.ndarray:
    im, _ = fix_sprite_image(base_tile.convert("RGBA"), palette=palette_path, remove_stray=False)
    return np.array(im)


def _edge_fields(w: int, h: int, seed: int = 0) -> dict[str, np.ndarray]:
    """Deterministic per-pixel fields, periodic with the tile, so edges line up across tiles."""
    rng = np.random.default_rng(1009 + seed)
    s = max(1, min(w, h) // 16)
    g = rng.random((max(2, h // 4), max(2, w // 4)))
    ys, xs = np.mgrid[0:h, 0:w].astype(float)
    gy, gx = g.shape
    fx, fy = xs * gx / w, ys * gy / h
    x0, y0 = fx.astype(int) % gx, fy.astype(int) % gy
    tx, ty = fx % 1.0, fy % 1.0
    wob = (g[y0, x0] * (1 - tx) + g[y0, (x0 + 1) % gx] * tx) * (1 - ty) + \
          (g[(y0 + 1) % gy, x0] * (1 - tx) + g[(y0 + 1) % gy, (x0 + 1) % gx] * tx) * ty
    blades = np.zeros(w, bool)
    x = int(rng.integers(0, 3))
    while x < w:
        blades[x] = True
        x += int(rng.integers(2, 5)) * s
    lipwob = np.zeros(w, int)
    for x in range(w):
        lipwob[x] = int(wob[0, x] > 0.55) * s
    # Scalloped top edge for organic terrain: mounds 2-4 px wide standing 1-2 px proud of the inset.
    tuft = np.zeros(w, int)
    x = int(rng.integers(0, 3))
    while x < w:
        width = int(rng.integers(2, 5)) * s
        peak = int(rng.integers(1, 3)) * s
        for k in range(width):
            tuft[(x + k) % w] = max(tuft[(x + k) % w], peak if 0 < k < width - 1 or width <= 2 else s)
        x += width + int(rng.integers(1, 4)) * s
    side = np.array([int(wob[y, 0] > 0.6) * s for y in range(h)])
    return {"wob": wob, "chip": rng.random((h, w)) < 0.2, "blades": blades,
            "blade_h": rng.integers(1, 3, size=w) * s, "lipwob": lipwob, "tuft": tuft, "side": side,
            "s": np.array(s)}


def _dilate8(m: np.ndarray) -> np.ndarray:
    p = np.pad(m, 1, constant_values=False)
    h, w = m.shape
    out = m.copy()
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            out |= p[1 + dy:1 + dy + h, 1 + dx:1 + dx + w]
    return out


def _depth_and_side(solid: np.ndarray, reach: int) -> tuple[np.ndarray, np.ndarray]:
    """Chebyshev distance of each solid pixel to the nearest non-solid one (capped at reach + 1), and
    the sum of (dx + dy) over the nearest non-solid pixels (< 0: exposed toward the top-left)."""
    solid = np.ascontiguousarray(solid, dtype=bool)
    depth, side = _depth_and_side_cached(solid.tobytes(), solid.shape, int(reach))
    return depth.copy(), side.copy()


@functools.lru_cache(maxsize=1024)
def _depth_and_side_cached(raw: bytes, shape: tuple[int, int], reach: int) -> tuple[np.ndarray, np.ndarray]:
    """:func:`_depth_and_side` of one mask (the 16 / 47 blob masks repeat across terrains and calls)."""
    solid = np.frombuffer(raw, dtype=bool).reshape(shape)
    h, w = solid.shape
    empty = ~solid
    big = reach + 1
    depth = np.full((h, w), big, dtype=np.int64)
    side = np.zeros((h, w), dtype=np.int64)
    pe = np.pad(empty, reach, constant_values=False)
    for r in range(1, reach + 1):
        ring_hit = np.zeros((h, w), dtype=bool)
        ring_sum = np.zeros((h, w), dtype=np.int64)
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                if max(abs(dx), abs(dy)) != r:
                    continue
                hit = pe[reach + dy:reach + dy + h, reach + dx:reach + dx + w]
                ring_hit |= hit
                ring_sum += hit * (dx + dy)
        new = ring_hit & (depth == big) & solid
        depth[new] = r
        side[new] = ring_sum[new]
    return depth, side


def _up_distance(solid: np.ndarray, reach: int) -> np.ndarray:
    """Distance straight up to the nearest non-solid pixel (reach + 1 when farther or none)."""
    h, w = solid.shape
    d = np.full((h, w), reach + 1, dtype=np.int64)
    for r in range(reach, 0, -1):
        up = np.zeros((h, w), bool)
        up[r:, :] = ~solid[:-r, :]
        d[up & solid] = r
    return d


def _side_distance(solid: np.ndarray, reach: int) -> np.ndarray:
    """Distance straight left or right (whichever is nearer) to the nearest non-solid pixel."""
    h, w = solid.shape
    d = np.full((h, w), reach + 1, dtype=np.int64)
    for r in range(reach, 0, -1):
        hit = np.zeros((h, w), bool)
        hit[:, r:] |= ~solid[:, :-r]
        hit[:, :-r] |= ~solid[:, r:]
        d[hit & solid] = r
    return d


def _render_tile(base: np.ndarray, neigh: dict[str, bool], colors: dict[str, RGB], border_px: int, outline: bool,
                 style: str = "plain", view: str = "top", blades: bool = False,
                 fields: dict[str, np.ndarray] | None = None) -> tuple[np.ndarray, int]:
    """Shade one tile; returns `(rgba, collision_top)`.

    The tile and its 8 neighbour cells form a 3x3 canvas (padded with solid so only real neighbours
    expose edges). Organic edges are inset by a periodic wobble, side-view tops by the grass lip, outer
    corners lose their corner pixel, then distance bands paint contour / highlight / shadow.
    """
    h, w = base.shape[:2]
    fields = fields or _edge_fields(w, h)
    s = int(fields["s"])
    lip_off = 2 * s if view == "side" else 0
    reach = max(border_px + 4, lip_off + 6 * s)
    S = np.ones((3 * h + 2 * reach, 3 * w + 2 * reach), dtype=bool)
    oy, ox = reach, reach
    S[oy:oy + 3 * h, ox:ox + 3 * w] = False
    S[oy + h:oy + 2 * h, ox + w:ox + 2 * w] = True
    for d, (dx, dy) in DIR_OFFSETS.items():
        if neigh[d]:
            S[oy + (1 + dy) * h:oy + (2 + dy) * h, ox + (1 + dx) * w:ox + (2 + dx) * w] = True
    H, W = S.shape
    yy, xx = np.mgrid[0:H, 0:W]
    fy, fx = (yy - oy) % h, (xx - ox) % w

    depth0, _ = _depth_and_side(S, reach)
    up0 = _up_distance(S, reach)
    removed = np.zeros_like(S)
    if style == "organic" and view == "top":
        # Directional distances to the empty cells: tops are scalloped, sides wobble, bottoms stay straight.
        top_inset = 2 * s - fields["tuft"][fx]
        side_inset = fields["side"][fy]
        lr = _side_distance(S, reach)
        removed |= S & (up0 <= top_inset)
        removed |= S & (lr <= side_inset) & (up0 > 2 * s)
    if view == "side":
        lipwob = fields["lipwob"][fx]
        removed |= S & (up0 <= lip_off)
        if style == "organic":
            lr = _side_distance(S, reach)
            removed |= S & (lr <= fields["side"][fy]) & (up0 > lip_off + 3 * s + lipwob)
    # Round outer corners: a solid pixel with 5+ exposed 8-neighbours is a convex corner tip.
    exposed = ~S | removed
    cnt = np.zeros(S.shape, dtype=np.int64)
    pe = np.pad(exposed, 1, constant_values=False)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx or dy:
                cnt += pe[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
    removed |= S & ~removed & (cnt >= 5)
    solid = S & ~removed

    depth, side = _depth_and_side(solid, reach)
    up = _up_distance(solid, reach) if view == "side" else None

    win = (slice(oy + h, oy + 2 * h), slice(ox + w, ox + 2 * w))
    sol = solid[win]
    dep = depth[win]
    sid = side[win]
    out = base.copy()
    opaque = out[..., 3] >= 128

    def paint(mask: np.ndarray, col: RGB) -> None:
        m = mask & opaque
        out[m, :3] = col
        out[m, 3] = 255

    band = dep - (1 if outline else 0)
    in_bevel = sol & (band >= 1) & (band <= border_px)
    hi, lo, mid = sid < 0, sid > 0, sid == 0
    paint(in_bevel & hi & (band == 1), colors["highlight"])
    paint(in_bevel & hi & (band > 1), colors["highlight2"])
    paint(in_bevel & lo & (band == 1), colors["shadow"])
    paint(in_bevel & lo & (band > 1), colors["shadow2"])
    paint(in_bevel & mid, colors["accent"])
    if style == "masonry":
        chip = fields["chip"] & in_bevel & hi & (band == 1)
        paint(chip, colors["highlight2"])
    if outline:
        paint(sol & (dep == 1), colors["outline"])

    collision_top = 0
    if view == "side" and "lip0" in colors:
        u = up[win]
        lw = fields["lipwob"][None, :]
        top_lit = sol & (u <= reach) & (up0[win] <= lip_off + 4 * s + 2)
        lipd = 3 * s + lw
        paint(top_lit & (u <= s), colors["lip4"])
        paint(top_lit & (u > s) & (u <= 2 * s), colors["lip3"])
        paint(top_lit & (u > 2 * s) & (u < lipd), colors["lip2"])
        paint(top_lit & (u == lipd), colors["lip1"])
        paint(top_lit & (u == lipd + 1), colors["outline"])
        if top_lit.any():
            collision_top = lip_off if not neigh["n"] else 0
    out[~sol] = 0
    if blades and view == "side":
        # Blade tips stand in the transparent margin above an exposed top (side view).
        tone = colors.get("lip3", colors["highlight"])
        u0 = up0[win]
        u = up[win]
        for x in np.nonzero(fields["blades"])[0]:
            for y in range(h - 1):
                if not sol[y, x] and sol[y + 1, x] and u[y + 1, x] == 1 and u0[y + 1, x] == lip_off + 1:
                    for k in range(int(fields["blade_h"][x])):
                        if y - k >= 0 and not sol[y - k, x]:
                            out[y - k, x, :3] = tone
                            out[y - k, x, 3] = 255
                    break
    out[out[..., 3] < 128] = 0
    return out, collision_top


# --------------------------------------------------------------------------------------------
# Per-terrain edges (round 2): grass, dirt, water, curb; and two-terrain transitions
# --------------------------------------------------------------------------------------------

# Two-terrain transition sets: source name -> (upper terrain, lower terrain). The upper terrain is drawn
# with its own edge over the lower one; cells that are all lower terrain use the lower terrain's tiles.
TRANSITIONS = {"grass_dirt": ("grass", "dirt"), "grass_water": ("grass", "water"), "dirt_water": ("dirt", "water")}
TERRAIN_EDGE_STYLES = ("grass", "dirt", "water", "curb")
# Kinds whose autotile animates (two frames side by side in the sheet, a Godot tile animation).
ANIMATED_AUTOTILE = ("water",)


def _dir_dist(m: np.ndarray, dy: int, dx: int, reach: int) -> np.ndarray:
    """Distance from each pixel of `m` to the first non-`m` pixel in direction (dy, dx), capped at reach + 1."""
    h, w = m.shape
    d = np.full((h, w), reach + 1, dtype=np.int64)
    for r in range(reach, 0, -1):
        hit = np.zeros((h, w), bool)
        ys0, ys1 = max(0, -dy * r), h - max(0, dy * r)
        xs0, xs1 = max(0, -dx * r), w - max(0, dx * r)
        hit[ys0:ys1, xs0:xs1] = ~m[ys0 + dy * r:ys1 + dy * r, xs0 + dx * r:xs1 + dx * r]
        d[hit & m] = r
    return d


def _canvas3(neigh: dict[str, bool], w: int, h: int, pad: int) -> np.ndarray:
    S = np.ones((3 * h + 2 * pad, 3 * w + 2 * pad), dtype=bool)
    S[pad:pad + 3 * h, pad:pad + 3 * w] = False
    S[pad + h:pad + 2 * h, pad + w:pad + 2 * w] = True
    for d, (dx, dy) in DIR_OFFSETS.items():
        if neigh[d]:
            S[pad + (1 + dy) * h:pad + (2 + dy) * h, pad + (1 + dx) * w:pad + (2 + dx) * w] = True
    return S


def _ramp_step(rgb: np.ndarray, ramp: list[RGB], step: int) -> np.ndarray:
    """Move each color of `rgb` (N x 3) `step` tones along `ramp` (dark -> light); colors not on the ramp
    take the ramp tone nearest in lightness."""
    r = np.array(ramp, dtype=np.int64)
    lab_r = oklab(r.astype(float))[:, 0]
    out = rgb.copy()
    if not len(rgb):
        return out
    lab = oklab(rgb.astype(float))[:, 0]
    pos = np.abs(lab[:, None] - lab_r[None, :]).argmin(1)
    tgt = np.clip(pos + step, 0, len(ramp) - 1)
    return r[tgt].astype(rgb.dtype)


def _render_terrain_edge(base: np.ndarray, neigh: dict[str, bool], style: str, ramp: list[RGB], fields: dict,
                         under: np.ndarray | None = None, under_ramp: list[RGB] | None = None, frame: int = 0,
                         contour: RGB | None = None) -> np.ndarray:
    """One tile of a per-terrain edge set (top view). `ramp` is the terrain's 5-tone material ramp.

    grass: scalloped clumps 2-4 px inside exposed sides; blade tips stand out into that margin over top and
    side edges and hang over bottom edges; a lit rim on top, a 2 px turf face (dark) under bottom edges; with
    a lower terrain the turf casts a 1-2 px shadow on it.
    dirt: a crumbling edge with loose crumbs outside it, darker toward the edge, no light rim.
    water: the banks on top and left shade a dark band, the bottom and right edges carry a dashed foam line
    that moves between the two frames.
    curb: cobbles end in a row of rectangular curb stones, lit on top, mortar between, a dark kerb face.
    Over a lower terrain the edge is drawn onto it (opaque result): grass and dirt cast a shadow, water
    banks get a wet band and a foam line on the water side.
    """
    h, w = base.shape[:2]
    s = int(fields["s"])
    pad = 8 * s
    S = _canvas3(neigh, w, h, pad)
    H, W = S.shape
    yy, xx = np.mgrid[0:H, 0:W]
    fy, fx = (yy - pad) % h, (xx - pad) % w
    reach = 6 * s
    up0 = _dir_dist(S, -1, 0, reach)
    dn0 = _dir_dist(S, 1, 0, reach)
    lf0 = _dir_dist(S, 0, -1, reach)
    rt0 = _dir_dist(S, 0, 1, reach)
    wob = fields["wob"][fy, fx]
    if style == "grass":
        inset_t = 3 * s - fields["tuft"][fx]                       # scalloped top (1-3 px)
        inset_b = 2 * s + (wob > 0.55).astype(int) * s             # turf face sits a little inside
        inset_s = 2 * s + (wob > 0.6).astype(int) * s
    elif style == "dirt":
        inset_t = s + (wob > 0.5).astype(int) * s
        inset_b = s + (wob > 0.45).astype(int) * s
        inset_s = s + (wob > 0.55).astype(int) * s
    elif style == "water":
        inset_t = inset_b = inset_s = np.full((H, W), s) + (wob > 0.7).astype(int)
    else:  # curb
        inset_t = inset_b = inset_s = np.zeros((H, W), int)
    M = S & (up0 > inset_t) & (dn0 > inset_b) & (lf0 > inset_s) & (rt0 > inset_s)
    # round convex corners (a pixel with 5+ empty 8-neighbours)
    pe = np.pad(~M, 1, constant_values=True)
    cnt = sum(pe[1 + dy:1 + dy + H, 1 + dx:1 + dx + W].astype(int) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dx or dy)
    M &= ~(cnt >= 5)
    up = _dir_dist(M, -1, 0, reach)
    dn = _dir_dist(M, 1, 0, reach)
    lf = _dir_dist(M, 0, -1, reach)
    rt = _dir_dist(M, 0, 1, reach)
    win = (slice(pad + h, pad + 2 * h), slice(pad + w, pad + 2 * w))
    m = M[win]
    u, d, l_, r = up[win], dn[win], lf[win], rt[win]
    tone = {k: np.array(ramp[k], dtype=np.uint8) for k in range(len(ramp))}
    top_c = tone[0] if contour is None else np.array(contour, np.uint8)
    out = np.zeros((h, w, 4), np.uint8)
    if under is not None:
        out[:] = under
        out[..., 3] = 255
    out[m] = base[m]
    out[m, 3] = 255

    def paint(mask, col):
        out[mask, :3] = col
        out[mask, 3] = 255

    blades = fields["blades"]
    bh = fields["blade_h"]
    if style == "grass":
        paint(m & (r == 1), tone[1])
        paint(m & (l_ == 1), tone[3])
        paint(m & (u == 1), tone[3])
        paint(m & (u == 1) & ~blades[None, :], tone[2] if s == 1 else tone[3])
        paint(m & (d == 2), tone[1])
        paint(m & (d == 1), top_c)
        # blade tips: up over top edges, hanging over bottom edges, short ones out of the sides
        U = (~M) & np.roll(M, -1, 0)  # empty pixels right above the mass
        B = (~M) & np.roll(M, 1, 0)   # empty pixels right below the mass
        for y in range(h):
            for x in range(w):
                Y, X = y + pad + h, x + pad + w
                if blades[x] and U[Y, X] and S[Y, X]:
                    for k in range(int(bh[x])):
                        if y - k >= 0 and not M[Y - k, X] and S[Y - k, X]:
                            out[y - k, x, :3] = tone[3 if k == 0 or s == 1 else 4]
                            out[y - k, x, 3] = 255
                if blades[(x + 2) % w] and B[Y, X] and S[Y, X] and x % 3 == 0:
                    out[y, x, :3] = tone[1]
                    out[y, x, 3] = 255
        side_tip = (~M) & S & (np.roll(M, 1, 1) | np.roll(M, -1, 1)) & (fields["chip"][fy, fx])
        st = side_tip[win] & ~m
        paint(st, tone[2])
        if under is not None:  # the turf casts a short shadow on the lower terrain
            sh = (~M) & ~side_tip & ((np.roll(M, 1, 0) | np.roll(M, 2 * s, 0)) | np.roll(M, 1, 1)) & S
            shw = sh[win] & ~m & (out[..., 3] == 255)
            shw &= ~(np.all(out[..., :3] == tone[3], -1) | np.all(out[..., :3] == tone[4], -1) |
                     np.all(out[..., :3] == tone[1], -1) | np.all(out[..., :3] == tone[2], -1))
            if under_ramp is not None and shw.any():
                out[shw, :3] = _ramp_step(out[shw, :3].astype(np.int64), under_ramp, -1)
    elif style == "dirt":
        paint(m & ((u == 1) | (l_ == 1)), tone[1])
        paint(m & ((d == 1) | (r == 1)), top_c)
        paint(m & ((d == 2) | (r == 2)) & ~((d == 1) | (r == 1)), tone[1])
        # crumbs: 2 px clods just outside the edge, never touching it
        zone = (~M) & S
        near = zone & ~np.roll(M, 1, 0) & ~np.roll(M, -1, 0) & ~np.roll(M, 1, 1) & ~np.roll(M, -1, 1)
        far = (up0 > 0) & ((_dir_dist(~M, 1, 0, 3 * s) <= 2 * s) | (_dir_dist(~M, -1, 0, 3 * s) <= 2 * s) |
                           (_dir_dist(~M, 0, 1, 3 * s) <= 2 * s) | (_dir_dist(~M, 0, -1, 3 * s) <= 2 * s))
        seed = fields["chip"][fy, fx] & (fields["wob"][fy, fx] > 0.6)
        cr = (near & far & seed)[win] & ~m
        cr2 = cr | (np.roll(cr, 1, 1) & (near & far)[win] & ~m)
        paint(cr2, tone[2])
        paint(cr & ~np.roll(cr, -1, 1), tone[1])
        if under is not None and under_ramp is not None:
            sh = ((~M) & np.roll(M, 1, 0) & S)[win] & ~m & ~cr2
            if sh.any():
                out[sh, :3] = _ramp_step(out[sh, :3].astype(np.int64), under_ramp, -1)
    elif style == "water":
        paint(m & ((u <= 2 * s) | (l_ <= 2 * s)), tone[1])
        paint(m & ((u == 1) | (l_ == 1)), tone[0] if contour is None else top_c)
        foam_edge = m & ((d == 1) | (r == 1)) & ~((u <= 2 * s) | (l_ <= 2 * s))
        dash = ((fx + fy + 2 * frame) // (2 * s)) % 3 != 0
        paint(foam_edge & dash[win], tone[4])
        paint(foam_edge & ~dash[win], tone[3])
        paint(m & ((d == 2) | (r == 2)) & dash[win] & ~((u <= 2 * s) | (l_ <= 2 * s)) & ~foam_edge, tone[3])
    else:  # curb stones along exposed edges
        edge = m & ((u <= 3 * s) | (d <= 3 * s) | (l_ <= 3 * s) | (r <= 3 * s))
        horiz = (u <= 3 * s) | (d <= 3 * s)
        along = np.where(horiz, fx[win], fy[win])
        joint = (along % (5 * s)) == 0
        out[edge, :3] = tone[2]
        paint(edge & joint, tone[0])
        paint(edge & ((u == 1) | (l_ == 1)) & ~joint, tone[4])
        paint(edge & ((u == 2) | (l_ == 2)) & ~joint & (s > 1), tone[3])
        paint(edge & ((d == 1) | (r == 1)), top_c)
        paint(edge & ((d == 2) | (r == 2)) & ~joint, tone[1])
        inner = m & ((u == 3 * s + 1) | (d == 3 * s + 1) | (l_ == 3 * s + 1) | (r == 3 * s + 1))
        paint(inner, tone[0])
    if under is not None and under_ramp is not None and fields.get("under_water"):
        # land over water: a wet band on the land's edge and a dashed foam line on the water beside it
        wet = m & ((u <= s) | (d <= 2 * s) | (l_ <= s) | (r <= s)) & (style != "grass")
        if wet.any():
            out[wet, :3] = _ramp_step(out[wet, :3].astype(np.int64), ramp, -1)
        ring = (~M) & S & ((np.roll(M, -2 * s, 0) | np.roll(M, 2 * s, 0) | np.roll(M, 2 * s, 1) | np.roll(M, -2 * s, 1))
                           & ~(np.roll(M, -1, 0) | np.roll(M, 1, 0) | np.roll(M, 1, 1) | np.roll(M, -1, 1)))
        dash = ((fx + fy + 2 * frame) // (2 * s)) % 3 != 0
        foam = (ring & dash)[win] & ~m
        out[foam, :3] = np.array(under_ramp[4], np.uint8)
    if under is None:
        out[~m & (out[..., 3] < 255)] = 0
    return out


def _terrain_ramp(kind: str, palette_path, base: np.ndarray) -> list[RGB]:
    mat = KIND_STYLE.get(kind, (None, None))[0] or "neutral"
    return [tuple(int(v) for v in c) for c in _material_ramp(palette_path, mat, 5)]


def generate_autotile(
    base_tile: Image.Image,
    palette_path: str | None = None,
    layout: str = "blob16",
    border_px: int = 2,
    outline: bool = True,
    style: str = "auto",
    view: str = "top",
    kind: str | None = None,
    outline_color: str = "dark",
    extra_bases: list[Image.Image] | None = None,
    weights: list[float] | None = None,
    under: Image.Image | None = None,
    under_kind: str | None = None,
    under_bases: list[Image.Image] | None = None,
    under_weights: list[float] | None = None,
    frames: int | None = None,
) -> tuple[Image.Image, dict]:
    """Build a blob autotile sheet from a seamless base tile; returns `(sheet, metadata)`.

    `layout="blob16"` emits 16 tiles (4x4 sheet, tile index == 4-bit mask N=1/E=2/S=4/W=8);
    `layout="blob47"` emits the 47 unique 8-bit blob tiles sorted by mask on an 8x6 sheet (the
    last cell stays empty). `border_px` is the bevel width inside the 1px contour (no contour with
    `outline=False`; `outline_color="black"` draws it in `#000000` instead of the terrain's darkest
    color). `style` is the edge treatment: per terrain ``grass`` (scalloped clumps, blade tips over the
    edge, a turf face and cast shadow), ``dirt`` (crumbling, no light rim), ``water`` (bank shade, a foam
    line that moves over two frames), ``curb`` (cobble curb stones); generic ``organic``, ``masonry``
    (straight lip with a chipped highlight), ``plain``; or ``auto`` (from `kind`, the `mode8.tile` kind
    the base was made from; ``plain`` when unknown). `view="side"` draws platformer terrain: exposed tops
    get a grass lip with blade tips 2 px below the tile top (the collision polygon starts there), sides
    and undersides get the contour.

    `extra_bases` are interchangeable variants of the base tile: each becomes an extra fully-surrounded
    interior tile with the same peering bits / wangid as the plain interior, scattered by Godot and Tiled
    with `weights` (relative probabilities for [base] + extra_bases, e.g. `mode8.tile.variant_weights`),
    so big areas show no lattice. They fill the blob47 sheet's free cell first, then extra rows, and are
    listed in metadata ``variants``.

    `under` makes a two-terrain transition set: the base terrain is drawn with its edge over the `under`
    tile (opaque cells), and `under` (plus `under_bases`, weighted by `under_weights`) becomes the second
    terrain's plain tiles (metadata ``terrains``, per tile ``terrain`` and ``lower`` peering directions).
    `frames` (default 2 for water edges and land-over-water transitions, else 1) lays a second animation
    frame to the right of the first (``frames`` and ``frame_offset`` in the metadata).

    With `palette_path` the base tile is snapped to the palette and every shade comes from it;
    otherwise shades come from the base tile's own colors (plus the default foliage ramp for a
    side-view lip). Metadata lists each tile's mask, atlas cell, neighbour flags, Godot peering bits,
    Tiled wangid and collision polygon.
    """
    if layout not in LAYOUTS:
        raise InputError(f"unknown autotile layout '{layout}'; choose from {', '.join(LAYOUTS)}", param="layout")
    if style not in EDGE_STYLES:
        raise InputError(f"unknown edge style '{style}'; choose from {', '.join(EDGE_STYLES)}", param="style")
    if view not in VIEWS:
        raise InputError(f"unknown view '{view}'; choose from {', '.join(VIEWS)}", param="view")
    if outline_color not in OUTLINE_COLORS:
        raise InputError(f"unknown outline color '{outline_color}'; choose from {', '.join(OUTLINE_COLORS)}",
                         param="outline_color")
    if border_px < 0:
        raise InputError("border_px must be >= 0", param="border_px")
    check_size(base_tile.size, "source", MAX_CANVAS_SIDE)  # the base tile's side (mode8.limits)
    pal_path = _resolve_palette_path(palette_path)
    base = _prepare_base(base_tile, pal_path)
    th, tw = base.shape[:2]
    if border_px + 1 > min(tw, th) // 2:
        raise InputError(f"border_px={border_px} is too wide for a {tw}x{th} tile", param="border_px")
    material, kind_style = KIND_STYLE.get(kind or "", (None, "plain"))
    eff_style = kind_style if style == "auto" else style
    if view == "side" and eff_style in TERRAIN_EDGE_STYLES:
        eff_style = "organic"
    lip = view == "side"
    if lip and min(tw, th) < 16:
        raise InputError("side-view autotiles need tiles of at least 16x16", param="view")
    blades = lip or (eff_style == "organic" and material == "foliage")
    colors = _shade_colors(base, pal_path, material, outline_color, lip=lip)
    fields = _edge_fields(tw, th)
    terrain_edge = view == "top" and eff_style in TERRAIN_EDGE_STYLES
    under_arr = None
    under_ramp = None
    if under is not None:
        if under.size != (tw, th):
            raise InputError(f"the lower terrain tile is {under.size[0]}x{under.size[1]}, the base is {tw}x{th}",
                             param="under")
        under_arr = _prepare_base(under, pal_path)
        under_ramp = _terrain_ramp(under_kind or "", pal_path, under_arr) if under_kind else \
            _sorted_by_lightness([tuple(int(v) for v in c) for c in np.unique(
                under_arr[..., :3][under_arr[..., 3] >= 128].reshape(-1, 3), axis=0)])[:5]
        if not terrain_edge:
            eff_style = {"foliage": "grass", "earth": "dirt"}.get(material or "", "dirt")
            terrain_edge = view == "top"
        fields = dict(fields, under_water=(under_kind == "water"))
    if frames is None:
        frames = 2 if terrain_edge and (eff_style == "water" or under_kind == "water") else 1
    if frames not in (1, 2):
        raise InputError("frames must be 1 or 2", param="frames")
    ramp = _terrain_ramp(kind or "", pal_path, base) if (terrain_edge and kind in KIND_STYLE) else None
    if terrain_edge and ramp is None:
        ramp = [colors["outline"], colors["shadow"], colors["accent"], colors["highlight2"], colors["highlight"]]
    edge_contour = (0, 0, 0) if outline_color == "black" else None

    cols, rows = SHEET_GRID[layout]
    masks = layout_masks(layout)
    extras = []
    for eb in extra_bases or []:
        if eb.size != (tw, th):
            raise InputError(f"interior variant is {eb.size[0]}x{eb.size[1]}, the base tile is {tw}x{th}", param="extra_bases")
        extras.append(_prepare_base(eb, pal_path))
    lowers = []
    if under_arr is not None:
        lowers = [under_arr] + [_prepare_base(ub, pal_path) for ub in (under_bases or [])]
    n_cells = len(masks) + len(extras) + len(lowers)
    rows = max(rows, -(-n_cells // cols))
    sheet = np.zeros((rows * th, frames * cols * tw, 4), dtype=np.uint8)
    tiles: list[dict] = []

    def put(i: int, render) -> tuple[int, int]:
        c, r = i % cols, i // cols
        for f in range(frames):
            cell = render(f)
            sheet[r * th:(r + 1) * th, (f * cols + c) * tw:(f * cols + c + 1) * tw] = cell
        return c, r

    def peering_of(neigh: dict[str, bool]) -> tuple[list[str], list[str], list[int]]:
        dirs = ("n", "e", "s", "w") if layout == "blob16" else DIRS
        present = [GODOT_PEERING[d] for d in dirs if neigh[d]]
        absent = [GODOT_PEERING[d] for d in dirs if not neigh[d]]
        if layout == "blob16":
            wang = [(1 if neigh[d] else (2 if under_arr is not None else 0)) if d in ("n", "e", "s", "w") else 0
                    for d in TILED_WANG_ORDER]
        else:
            wang = [1 if neigh[d] else (2 if under_arr is not None else 0) for d in TILED_WANG_ORDER]
        return present, absent, wang

    for i, mask in enumerate(masks):
        neigh = _neighbors(mask, layout)
        ctop_box = [0]

        def render(f, neigh=neigh):
            if terrain_edge:
                return _render_terrain_edge(base, neigh, eff_style, ramp, fields, under_arr, under_ramp, f, edge_contour)
            cell, ctop = _render_tile(base, neigh, colors, border_px, outline, eff_style, view, blades, fields)
            ctop_box[0] = ctop
            return cell

        c, r = put(i, render)
        present, absent, wangid = peering_of(neigh)
        ctop = ctop_box[0]
        t = {
            "id": r * cols + c,
            "index": i,
            "mask": mask,
            "atlas": [c, r],
            "rect": [c * tw, r * th, tw, th],
            "neighbors": neigh,
            "godot_peering": present,
            "wangid": wangid,
            "collision": [[0, ctop], [tw, ctop], [tw, th], [0, th]],
        }
        if under_arr is not None:
            t["terrain"] = 0
            t["godot_peering_lower"] = absent
        tiles.append(t)

    full = next(t for t in tiles if all(t["neighbors"].values()))
    wts = list(weights) if weights else None
    if wts is not None and len(wts) != 1 + len(extras):
        raise InputError(f"weights has {len(wts)} entries for {1 + len(extras)} interior tiles", param="weights")
    if wts is not None:
        full["probability"] = round(float(wts[0]), 4)
    variants: list[dict] = []
    for k, eb in enumerate(extras, 1):
        i = len(masks) + k - 1

        def render(f, eb=eb):
            if terrain_edge:
                return _render_terrain_edge(eb, full["neighbors"], eff_style, ramp, fields, under_arr, under_ramp, f,
                                            edge_contour)
            return _render_tile(eb, full["neighbors"], colors, border_px, outline, eff_style, view, blades, fields)[0]

        c, r = put(i, render)
        variants.append({**{k2: v for k2, v in full.items() if k2 not in ("id", "index", "atlas", "rect", "probability")},
                         "id": r * cols + c, "variant": k, "atlas": [c, r], "rect": [c * tw, r * th, tw, th],
                         "probability": round(float(wts[k]), 4) if wts is not None else 1.0})
    lower_tiles: list[dict] = []
    if lowers:
        uw = list(under_weights) if under_weights else [1.0] * len(lowers)
        if len(uw) != len(lowers):
            raise InputError(f"under_weights has {len(uw)} entries for {len(lowers)} lower tiles", param="under_weights")
        for k, lb in enumerate(lowers):
            i = len(masks) + len(extras) + k
            c, r = put(i, lambda f, lb=lb: lb)
            lower_tiles.append({
                "id": r * cols + c, "variant": k, "atlas": [c, r], "rect": [c * tw, r * th, tw, th],
                "terrain": 1, "mask": 0, "neighbors": {d: False for d in DIRS}, "godot_peering": [],
                "godot_peering_lower": [GODOT_PEERING[d] for d in (("n", "e", "s", "w") if layout == "blob16" else DIRS)],
                "wangid": [2 if (layout != "blob16" or d in ("n", "e", "s", "w")) else 0 for d in TILED_WANG_ORDER],
                "collision": [[0, 0], [tw, 0], [tw, th], [0, th]], "probability": round(float(uw[k]), 4),
            })

    meta = {
        "app": "mode8",
        "version": __version__,
        "format_version": AUTOTILE_MANIFEST_VERSION,
        "mode8_version": __version__,
        "layout": layout,
        "view": view,
        "style": eff_style,
        "kind": kind,
        "tile_size": [tw, th],
        "columns": cols,
        "rows": rows,
        "tile_count": len(tiles),
        "sheet_size": [frames * cols * tw, rows * th],
        "bits": BLOB16_BITS if layout == "blob16" else BLOB47_BITS,
        "border_px": border_px,
        "outline": outline,
        "outline_color": outline_color,
        "palette": palette_label(pal_path),
        "colors": {k: "#%02x%02x%02x" % v for k, v in colors.items()},
        "mask_to_tile": {str(t["mask"]): t["atlas"] for t in tiles},
        "tiles": tiles,
        "variants": variants,
        "frames": frames,
        "frame_offset": [cols, 0],
    }
    if under_arr is not None:
        meta["terrains"] = [kind or "upper", under_kind or "lower"]
        meta["lower_tiles"] = lower_tiles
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


def build_godot_tileset(atlas_res_path: str, autotile_meta: dict, terrain_name: str = "terrain",
                        physics: bool = True, occluders: bool = False, crisp: bool = True) -> str:
    """Return the text of a Godot 4 `TileSet` `.tres` with one terrain and per-tile peering bits.

    `blob16` sheets use terrain mode `Match Sides` (2); `blob47` sheets use `Match Corners and
    Sides` (0). Paint with the terrain in the TileMapLayer editor to autotile. `atlas_res_path` is the
    texture path as written into the file: relative to the `.tres` (``terrain_autotile.png``) or a
    ``res://`` path (see :mod:`mode8.godot_paths`).

    A transition set (metadata ``terrains`` with two names) gets two terrains: its edge tiles have the
    upper terrain in the middle and the lower one on their open sides, the lower terrain's own tiles are
    terrain 1 on every side (paint either terrain and Godot picks the transitions). An animated set
    (metadata ``frames`` 2) gets a tile animation per tile (the second frame `columns` tiles to the right).

    `physics` adds physics layer 0 with one collision polygon per tile (the tile's ``collision`` rect
    from the metadata, full tile by default; a side-view top starts at its grass lip), so a
    `CharacterBody2D` stands on painted terrain. `occluders` adds occlusion layer 0 with the same
    polygons for `LightOccluder2D` shadows. `crisp` wraps the atlas in a `CanvasTexture` with nearest
    filtering, so the tiles stay sharp in a project left at Godot's default linear filter.
    """
    check_ref(atlas_res_path, param="atlas_res_path")
    tw, th = (int(v) for v in autotile_meta["tile_size"])
    layout = autotile_meta.get("layout", "blob16")
    mode = 2 if layout == "blob16" else 0
    hx, hy = tw / 2.0, th / 2.0

    def poly(t: dict) -> str:
        pts = t.get("collision") or [[0, 0], [tw, 0], [tw, th], [0, th]]
        return ", ".join(f"{_num(x - hx)}, {_num(y - hy)}" for x, y in pts)

    two = len(autotile_meta.get("terrains") or []) == 2
    all_tiles = list(autotile_meta["tiles"]) + list(autotile_meta.get("variants", [])) + \
        list(autotile_meta.get("lower_tiles", []))
    polys: dict[str, str] = {}
    if occluders:
        for t in all_tiles:
            if int(t.get("terrain", 0)) == 0:
                polys.setdefault(poly(t), f"OccluderPolygon2D_{len(polys)}")
    subs = 1 + len(polys) + (1 if crisp else 0)
    lines = [
        f'[gd_resource type="TileSet" load_steps={1 + 1 + subs} format=3]',
        "",
        ext_resource("Texture2D", atlas_res_path, "1_atlas"),
        "",
    ]
    if crisp:
        lines += [
            '[sub_resource type="CanvasTexture" id="CanvasTexture_atlas"]',
            'diffuse_texture = ExtResource("1_atlas")',
            "texture_filter = 1",
            "",
        ]
    for pts, pid in polys.items():
        lines += [f'[sub_resource type="OccluderPolygon2D" id="{pid}"]', f"polygon = PackedVector2Array({pts})", ""]
    lines += [
        '[sub_resource type="TileSetAtlasSource" id="TileSetAtlasSource_autotile"]',
        'texture = SubResource("CanvasTexture_atlas")' if crisp else 'texture = ExtResource("1_atlas")',
        f"texture_region_size = Vector2i({tw}, {th})",
    ]
    frames = int(autotile_meta.get("frames", 1) or 1)
    cols = int(autotile_meta.get("columns", 1))
    for t in all_tiles:
        c, r = (int(v) for v in t["atlas"])
        if frames > 1:  # frame k of this tile sits `cols` tiles further right (see generate_autotile)
            lines.append(f"{c}:{r}/animation_separation = Vector2i({cols - 1}, 0)")
            lines.append(f"{c}:{r}/animation_speed = {_num(float(autotile_meta.get('fps', 3)))}")
            lines.append(f"{c}:{r}/animation_frames_count = {frames}")
            for k in range(frames):
                lines.append(f"{c}:{r}/animation_frame_{k}/duration = 1.0")
        key = f"{c}:{r}/0"
        lines.append(f"{key} = 0")
        if "probability" in t:
            lines.append(f"{key}/probability = {_num(float(t['probability']))}")
        if occluders and int(t.get("terrain", 0)) == 0:
            lines.append(f'{key}/occlusion_layer_0/polygon_0/polygon = SubResource("{polys[poly(t)]}")')
        lines.append(f"{key}/terrain_set = 0")
        lines.append(f"{key}/terrain = {int(t.get('terrain', 0))}")
        if physics and (int(t.get("terrain", 0)) == 0 or not two):
            lines.append(f"{key}/physics_layer_0/polygon_0/points = PackedVector2Array({poly(t)})")
        for bit in t.get("godot_peering", []):
            lines.append(f"{key}/terrains_peering_bit/{bit} = 0")
        if two:
            for bit in t.get("godot_peering_lower", []):
                lines.append(f"{key}/terrains_peering_bit/{bit} = 1")
    lines += [
        "",
        "[resource]",
        f"tile_size = Vector2i({tw}, {th})",
    ]
    if occluders:
        lines.append("occlusion_layer_0/light_mask = 1")
    if physics:
        lines.append("physics_layer_0/collision_layer = 1")
    lines += [
        "terrain_set_0/mode = %d" % mode,
        f'terrain_set_0/terrain_0/name = "{_gd_str(terrain_name)}"',
        "terrain_set_0/terrain_0/color = Color(0.25, 0.45, 0.85, 1)",
    ]
    if two:
        lower = autotile_meta["terrains"][1]
        lines += [f'terrain_set_0/terrain_1/name = "{_gd_str(str(lower))}"',
                  "terrain_set_0/terrain_1/color = Color(0.85, 0.6, 0.25, 1)"]
    lines += [
        'sources/0 = SubResource("TileSetAtlasSource_autotile")',
        "",
    ]
    return "\n".join(lines)


def _num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else repr(float(v))


def build_tiled_tsx(atlas_filename: str, autotile_meta: dict, name: str = "tileset") -> str:
    """Return the XML text of a Tiled `.tsx` tileset with a Wang set for the sheet.

    `blob16` sheets get an `edge` Wang set, `blob47` sheets a `mixed` (corners + edges) set. A transition
    set gets a second Wang color for its lower terrain; interior variants carry their probability and an
    animated sheet (``frames`` 2) a two-frame tile animation.
    """
    tw, th = (int(v) for v in autotile_meta["tile_size"])
    cols, rows = int(autotile_meta["columns"]), int(autotile_meta["rows"])
    frames = int(autotile_meta.get("frames", 1) or 1)
    fcols = cols * frames
    layout = autotile_meta.get("layout", "blob16")
    wtype = "edge" if layout == "blob16" else "mixed"
    q = xml_escape.quoteattr

    def tid(t: dict) -> int:
        c, r = (int(v) for v in t["atlas"])
        return r * fcols + c

    tiles = list(autotile_meta["tiles"]) + list(autotile_meta.get("variants", []))
    lowers = list(autotile_meta.get("lower_tiles", []))
    center = next((tid(t) for t in autotile_meta["tiles"]
                   if all(t["wangid"][i] == 1 for i in range(0, 8, 1 if wtype == "mixed" else 2))), -1)
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<tileset version="1.10" tiledversion="1.10.2" name={q(name)} tilewidth="{tw}" tileheight="{th}" '
        f'tilecount="{fcols * rows}" columns="{fcols}">',
        f' <image source={q(atlas_filename)} width="{fcols * tw}" height="{rows * th}"/>',
    ]
    for t in tiles + lowers:
        prob = t.get("probability")
        anim = frames > 1
        if prob is None and not anim:
            continue
        attr = f' probability="{_num(float(prob))}"' if prob is not None else ""
        if not anim:
            out.append(f' <tile id="{tid(t)}"{attr}/>')
            continue
        out.append(f' <tile id="{tid(t)}"{attr}>')
        out.append("  <animation>")
        for k in range(frames):
            out.append(f'   <frame tileid="{tid(t) + k * cols}" duration="333"/>')
        out += ["  </animation>", " </tile>"]
    out += [
        " <wangsets>",
        f'  <wangset name={q(name)} type="{wtype}" tile="{center}">',
        f'   <wangcolor name={q(name)} color="#4073d9" tile="{center}" probability="1"/>',
    ]
    if autotile_meta.get("terrains") and len(autotile_meta["terrains"]) == 2:
        lo_tile = tid(lowers[0]) if lowers else -1
        out.append(f'   <wangcolor name={q(str(autotile_meta["terrains"][1]))} color="#d99940" tile="{lo_tile}" probability="1"/>')
    for t in tiles + lowers:
        out.append(f'   <wangtile tileid="{tid(t)}" wangid="{",".join(str(int(v)) for v in t["wangid"])}"/>')
    out += ["  </wangset>", " </wangsets>", "</tileset>", ""]
    return "\n".join(out)


def _load_base(base_tile_or_kind: str, palette_path: str | None, size=None, variant: int = 0) -> tuple[Image.Image, str]:
    if os.path.isfile(base_tile_or_kind):
        with Image.open(base_tile_or_kind) as im:
            return im.convert("RGBA"), "file"
    from .tile import TILE_KINDS, generate_tile_image

    if base_tile_or_kind in TILE_KINDS:
        if base_tile_or_kind == "ground_top":  # the autotile draws its own lip: start from the fill
            base_tile_or_kind = "ground_fill"
        im, _, _ = generate_tile_image(base_tile_or_kind, palette_path, size, variant=variant)
        return im, "kind"
    raise InputError(
        f"{base_tile_or_kind!r} is neither an existing tile PNG nor a tile kind ({', '.join(TILE_KINDS)})",
        param="source",
    )


def _is_tileset_tres(path: str) -> bool:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            head = fh.read(200)
    except OSError:
        return False
    return head.lstrip().startswith('[gd_resource type="TileSet"')


def export_autotile(
    base_tile_or_kind: str,
    out_dir: str,
    name: str = "terrain",
    palette_path: str | None = None,
    layout: str = "blob16",
    formats: list[str] | None = None,
    godot_res_prefix: str | None = None,
    border_px: int = 2,
    style: str = "auto",
    view: str | None = None,
    outline_color: str = "dark",
    physics: bool = True,
    occluders: bool = False,
    size: tuple[int, int] | None = None,
    variant: int = 0,
    interior_variants: int | None = None,
) -> dict:
    """Generate an autotile sheet + JSON (+ Godot `TileSet.tres` / Tiled `.tsx`) and return a report.

    `base_tile_or_kind` is a tile PNG path or a `mode8.tile` kind (e.g. `grass`, `brick`,
    `ground_fill`); a kind also picks the edge style (`style="auto"`) and, for `ground_top` /
    `ground_fill`, the side view (`view` defaults to ``"side"`` for those, ``"top"`` otherwise).
    `size` and `variant` are passed to the tile generator for kinds. Writes `<name>_base.png`,
    `<name>_autotile.png`, `<name>_autotile.json`, and per `formats` (default: both) `<name>.tres`
    (`godot`) and `<name>.tsx` (`tiled`).

    The `.tres` points at the sheet relative to itself by default, so the folder can be dropped at
    any `res://` depth; `godot_res_prefix="res://..."` writes `<prefix>/<name>_autotile.png` instead.
    It has a physics layer (`physics=False` to omit) and optionally light occluders. An existing
    `<name>.tres` that is not a TileSet is never overwritten (:class:`~mode8.errors.AssetExistsError`).
    The manifest stores the palette's name, never an absolute path. The base tile's seam lint and the
    sheet's pixel lint are reported.

    `interior_variants` (kinds only) is how many interchangeable interior tiles the sheet carries
    (variants `variant` .. `variant + n - 1`, scattered by Godot and Tiled with the calm / light / feature
    probabilities of :func:`mode8.tile.variant_weights`); the default is ``mode8.tile.TERRAIN_VARIANTS`` (8)
    for the weighted terrains (grass, dirt, water, ground_fill, cobble, scifi_panel), else 2 for `blob47`
    and 1 for `blob16`.

    `base_tile_or_kind` may also name a transition (:data:`TRANSITIONS`: ``grass_dirt``, ``grass_water``,
    ``dirt_water``): the upper terrain's edge drawn over the lower terrain, as a two-terrain TileSet.
    Water edges and land-over-water transitions are two animation frames wide.
    """
    validate_output_name(name, "autotile name")
    if formats is not None and not list(formats):
        raise InputError(f"no autotile formats given; omit formats for the default or choose from "
                         f"{', '.join(AUTOTILE_FORMATS)}", param="formats")
    formats = list(dict.fromkeys(formats)) if formats else list(AUTOTILE_FORMATS)
    unknown = [f for f in formats if f not in AUTOTILE_FORMATS]
    if unknown:
        raise InputError(f"unknown autotile format(s) {', '.join(unknown)}; choose from {', '.join(AUTOTILE_FORMATS)}", param="formats")
    prefix = normalize_prefix(godot_res_prefix)
    tres = os.path.join(out_dir, f"{name}.tres")
    if "godot" in formats and os.path.exists(tres) and not _is_tileset_tres(tres):
        raise AssetExistsError(f"{tres} exists and is not a Godot TileSet; refusing to overwrite it "
                               f"(pick another name or move the file)", asset=name, path=tres)
    pal_path = _resolve_palette_path(palette_path)
    from .tile import TERRAIN_VARIANTS, VARIANT_KINDS, WEIGHTED_KINDS, variant_weights

    lower = None
    if base_tile_or_kind in TRANSITIONS and not os.path.isfile(base_tile_or_kind):
        upper, lower = TRANSITIONS[base_tile_or_kind]
        base, _ = _load_base(upper, pal_path, size, variant)
        source, kind = "transition", upper
    else:
        base, source = _load_base(base_tile_or_kind, pal_path, size, variant)
        kind = base_tile_or_kind if source == "kind" else None
    if interior_variants is None:
        interior_variants = (TERRAIN_VARIANTS if ("ground_fill" if kind == "ground_top" else kind) in WEIGHTED_KINDS
                             else (2 if layout == "blob47" else 1))
    if isinstance(interior_variants, bool) or not isinstance(interior_variants, int) or not 1 <= interior_variants <= 16:
        raise InputError("interior_variants must be an integer from 1 to 16", param="interior_variants")
    extra_bases = []
    weights = None
    if kind is not None and kind in VARIANT_KINDS:
        extra_bases = [_load_base(kind, pal_path, size, variant + k)[0] for k in range(1, interior_variants)]
        weights = variant_weights("ground_fill" if kind == "ground_top" else kind, interior_variants, variant)
    under = under_bases = under_weights = None
    if lower is not None:
        under = _load_base(lower, pal_path, size, variant)[0]
        under_bases = [_load_base(lower, pal_path, size, variant + k)[0] for k in range(1, interior_variants)]
        under_weights = variant_weights(lower, interior_variants, variant)
    if view is None:
        view = "side" if kind in ("ground_top", "ground_fill") else "top"
    sheet, meta = generate_autotile(base, pal_path, layout=layout, border_px=border_px, style=style, view=view,
                                    kind="ground_fill" if kind == "ground_top" else kind, outline_color=outline_color,
                                    extra_bases=extra_bases, weights=weights, under=under, under_kind=lower,
                                    under_bases=under_bases, under_weights=under_weights)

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
        "view": view,
        "style": meta["style"],
        "formats": formats,
        "tile_size": meta["tile_size"],
        "tile_count": meta["tile_count"],
        "interior_variants": 1 + len(meta["variants"]),
        "weights": weights,
        "frames": meta.get("frames", 1),
        "terrains": meta.get("terrains"),
        "sheet": {"image": sheet_png, "json": meta_json, "size": meta["sheet_size"], "columns": meta["columns"], "rows": meta["rows"]},
        "palette": meta["palette"],
    }
    if "godot" in formats:
        res_path = godot_ref(sheet_png, referrer=tres, prefix=prefix, root=out_dir)
        _fsio.write_text(tres, build_godot_tileset(res_path, meta, terrain_name=name, physics=physics, occluders=occluders))
        files.append(tres)
        result["godot"] = {"tres": tres, "atlas_res_path": res_path, "physics": physics, "occluders": occluders}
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
    "EDGE_STYLES",
    "VIEWS",
    "KIND_STYLE",
    "palette_label",
    "blob47_masks",
    "canonical_blob47",
    "generate_autotile",
    "lint_tile_seams",
    "build_godot_tileset",
    "build_tiled_tsx",
    "export_autotile",
]
