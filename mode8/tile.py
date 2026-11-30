"""mode8.tile: procedural pixel-art terrain, side-view level pieces, a sci-fi kit, isometric ground, props,
weapons and HUD portraits.

Terrain is built from clusters, not scattered pixels, with one light direction (top-left), and every
material is shaded from a named ramp of the palette (:mod:`mode8.ramps`): bricks use the palette's ``brick``
ramp, grass its ``foliage`` ramp, and so on, never colors picked by luminance rank across the whole palette.

Kinds
-----
* Top-down terrain (seamless on both axes, opaque, no ``#000000``): ``grass``, ``dirt``, ``water``
  (2 frames), ``cobble``, ``brick``, ``scifi_panel``. Synthesized natively at any size from 8x8 up (16x16
  default; 32x32 draws the same features with twice the detail). The organic terrains ship *weighted
  variants* (:func:`variant_class`, :func:`variant_weights`): about 60% calm tiles, 25% light ones (a tuft,
  a pebble) and 15% feature tiles (flowers, a rock, a glint), their features placed on a 4x4-tile macro
  torus so no two variants share a layout. Mixed by weight they show no grid (:func:`tile_lattice`).
* Side-view level pieces (platformers): ``ground_top``, ``ground_fill``, ``wall_back``, ``ledge`` (one-way,
  seamless left/right) with end caps ``ledge_left`` / ``ledge_right`` on corbel brackets and a ``chain`` to
  hang it, ``pillar``, ``stair_step`` / ``stair_step_left`` (treads on a diagonal stringer; units stack
  diagonally), ``window_arch``, ``door`` (16x32).
* Sci-fi kit (side view, no stone or wood): ``scifi_door``, ``scifi_stair`` / ``scifi_stair_left``,
  ``catwalk``, ``pipe``, ``vent``, ``hazard_stripe``, ``wall_light``, ``scifi_crate``.
* Isometric: ``iso_grass``, ``iso_paving`` (2:1 diamonds, seamless on the iso lattice, no contour, weighted
  variants), props ``iso_tree``, ``iso_crate``, ``iso_chest``, ``iso_house`` (pitched roof); ``iso_tile`` is
  the older flagstone diamond.
* Props (transparent, crisp 1px outer contour in the palette's dark, D5; ``outline="black"`` forces
  ``#000000``): weapons, pickups, furniture, trees (``tree`` 24x32 and ``tree_small`` 16x24, three shapes
  each), ``bush``, ``rock``, ``flower``, and wall fixtures (``torch``, ``sconce``) on a riveted back plate,
  drawn at 8x16 and again at 16x32 for 32 px tiles. Ground props get contact-shadow decals
  (:func:`make_shadow`, :data:`SHADOW_KINDS`).

Palette contract: with a palette every color comes from that palette (``#000000`` only as a prop contour
when asked for, or when the palette has no other dark). Without a palette Mode 8's default material ramps
are used.
"""
from __future__ import annotations

import os
import zlib

import numpy as np
from PIL import Image, ImageDraw

from .errors import InputError, require_file
from .limits import check_size
from .lint import add_outer_outline
from .ramps import ramp as _material_ramp

TERRAIN_KINDS = ("grass", "dirt", "water", "cobble", "brick", "scifi_panel")
SIDE_KINDS = ("ground_top", "ground_fill", "wall_back", "ledge", "pillar", "stair_step", "window_arch", "door",
              "stair_step_left", "ledge_left", "ledge_right", "chain")
# The sci-fi kit (side view and its props): no stone, no wood.
SCIFI_KINDS = ("scifi_door", "scifi_stair", "scifi_stair_left", "catwalk", "pipe", "vent", "hazard_stripe",
               "wall_light", "scifi_crate")
# Isometric ground (2:1 diamonds, seamless on the iso lattice, no contour) and iso props.
ISO_GROUND_KINDS = ("iso_grass", "iso_paving")
ISO_KINDS = ISO_GROUND_KINDS + ("iso_tile", "iso_tree", "iso_crate", "iso_chest", "iso_house")

TILE_KINDS = (
    "brick",
    "platform",
    "stair_up",
    "stair_down",
    "sconce",
    "gate",
    "signpost",
    "whip",
    "whip_power",
    "knife",
    "flask",
    "shard",
    "heart",
    "hud_portrait",
    "sword",
    "potion",
    "gem",
    "crate",
    "chest",
    "torch",
    "grass",
    "dirt",
    "water",
    "cobble",
    "scifi_panel",
    "iso_tile",
    "tree",
    "coin",
    "energy_cell",
    "ground_top", "ground_fill", "wall_back", "ledge", "pillar", "stair_step", "window_arch", "door",
    # round 2
    "stair_step_left", "ledge_left", "ledge_right", "chain",
    "tree_small", "bush", "rock", "flower",
    "iso_grass", "iso_paving", "iso_tree", "iso_crate", "iso_chest", "iso_house",
) + SCIFI_KINDS
# Props drawn at a fixed native size (scaled with nearest-neighbor to another `size`), never seamless.
PROP_KINDS = tuple(k for k in TILE_KINDS if k not in TERRAIN_KINDS + SIDE_KINDS + ISO_GROUND_KINDS
                   + ("catwalk", "pipe", "hazard_stripe", "vent", "scifi_door", "scifi_stair", "scifi_stair_left"))

# Kinds that emit a second animation frame (written as `<stem>_2.png`).
ANIMATED_KINDS = ("sconce", "torch", "water", "wall_light")

# Props whose `variant` picks a different drawing (3 tree shapes, berry bush, 3 rocks, 3 flower colors).
PROP_VARIANTS = {"tree": 3, "tree_small": 3, "iso_tree": 3, "bush": 2, "rock": 3, "flower": 3}

# Kinds whose look depends on the `variant` seed (each variant is an interchangeable tile or drawing).
VARIANT_KINDS = TERRAIN_KINDS + SIDE_KINDS + ISO_GROUND_KINDS + (
    "catwalk", "pipe", "hazard_stripe", "scifi_door", "scifi_stair", "scifi_stair_left") + tuple(PROP_VARIANTS)

# Axes on which a kind repeats seamlessly: "xy" both, "x" left/right, "y" top/bottom, "iso" on the 2:1
# diamond lattice, "" none.
SEAMLESS_AXES = {
    "grass": "xy", "dirt": "xy", "water": "xy", "cobble": "xy", "brick": "xy", "scifi_panel": "xy",
    "ground_top": "x", "ground_fill": "xy", "wall_back": "xy", "ledge": "x", "pillar": "y",
    "stair_step": "", "window_arch": "", "door": "", "crate": "",
    "stair_step_left": "", "ledge_left": "", "ledge_right": "", "chain": "y",
    "iso_grass": "iso", "iso_paving": "iso",
    "catwalk": "x", "pipe": "y", "hazard_stripe": "x", "vent": "", "scifi_door": "", "scifi_stair": "",
    "scifi_stair_left": "", "scifi_crate": "",
}

# Props a top-down or isometric scene stands on the ground: they get a contact shadow decal
# (`make_shadow`, `generate_tile(..., shadow=True)`).
SHADOW_KINDS = ("tree", "tree_small", "bush", "rock", "flower", "chest", "crate", "signpost", "coin", "gem",
                "heart", "potion", "flask", "shard", "energy_cell", "iso_tree", "iso_crate", "iso_chest",
                "iso_house", "scifi_crate")

# Native sizes of the side-view pieces at scale 1.
SIDE_SIZES = {"door": (16, 32), "scifi_door": (16, 32), "iso_grass": (32, 16), "iso_paving": (32, 16)}

RGB = tuple[int, int, int]
RGBA = tuple[int, int, int, int]


# --------------------------------------------------------------------------- palette


class _Pal:
    """Material ramps on an optional palette (see :func:`mode8.ramps.ramp`), as RGBA tuples."""

    def __init__(self, palette) -> None:
        self.palette = palette
        self._cache: dict[tuple[str, int], list[RGBA]] = {}
        if palette is not None:
            self.ramp("neutral", 2)  # resolves the palette now: unknown names fail early

    def ramp(self, material: str, n: int) -> list[RGBA]:
        key = (material, n)
        if key not in self._cache:
            self._cache[key] = [(*c, 255) for c in _material_ramp(self.palette, material, n)]
        return self._cache[key]

    def full_ramp(self, material: str, n: int, values: int = 3) -> list[RGBA]:
        """`ramp`, completed to at least `values` values (P5) when the palette's ramp for `material` is short
        (see :func:`_complete_ramp`). For props drawn mostly in one material (a bush, a boulder)."""
        key = ("+" + material, n, values)
        if key not in self._cache:
            cols = [tuple(c[:3]) for c in self.ramp(material, n)]
            self._cache[key] = [(*c, 255) for c in _complete_ramp(cols, self.palette, n, values)]
        return self._cache[key]


_MIN_STEP = 0.06  # smallest OKLab L step that reads as a separate value (P5)
_HUE_FAMILY = 70.0  # a palette color within this hue of a ramp continues it ...
_HUE_SHIFTED = 95.0  # ... or within this, when it shifts the hue the way shading does (P6)


def _value_count(cols) -> int:
    from .ramps import oklch

    Ls = sorted(float(v) for v in oklch(np.array(cols, float))[:, 0])
    return 1 + sum(1 for a, b in zip(Ls, Ls[1:]) if b - a >= _MIN_STEP)


def _complete_ramp(cols: list[RGB], palette, n: int, values: int = 3) -> list[RGB]:
    """P5 for props: a palette whose ramp for a material has fewer than three values (cyberpunk_neon's
    foliage is two neon greens) gets the ramp extended the way the drafts do it (``drafts._complete_ramp``):
    borrow the palette color nearest the next value step at the dark end (then the light end) from the same
    hue family, never a grey under a colored material and never a near-black (the contour's job). A color up
    to 95 degrees away still continues the ramp when it moves the hue the way light does (a cooler shadow
    toward blue-violet, a warmer light away from it), e.g. a teal shadow under neon leaves. `values` is the
    number of values wanted (a 4-face drawing asks for 4). The palette's contour color (:func:`prop_outline_color`)
    is the outline, not a value of the material: a ramp that starts on it drops it and borrows instead.
    Returns `n` tones, dark to light; unchanged without a palette or when nothing fits."""
    from .pixelize import palette_colors
    from .ramps import COOL_POLE, _resample, hue_delta, oklch

    uniq = list(dict.fromkeys(tuple(int(v) for v in c) for c in cols))
    if palette is None:
        return list(cols)
    contour = prop_outline_color(palette)
    dropped = contour in uniq and len(uniq) > 1
    if dropped:
        uniq.remove(contour)
    if _value_count(uniq) >= values:
        return list(cols)
    lch = oklch(np.array(uniq, float))
    chrom = lch[:, 1] > 0.04
    fam = float(np.median(lch[chrom, 2])) if chrom.any() else None
    ramp_c = float(lch[:, 1].mean())
    pal = [c for c in dict.fromkeys(tuple(int(v) for v in c) for c in palette_colors(palette)) if c != (0, 0, 0)]
    plch = oklch(np.array(pal, float))
    ramp_cols = list(uniq)
    for _ in range(values - 1):
        if _value_count(ramp_cols) >= values:
            break
        Ls = [float(v) for v in oklch(np.array(ramp_cols, float))[:, 0]]
        best = None
        for end in ("dark", "light"):
            edge = min(Ls) if end == "dark" else max(Ls)
            target = edge - 0.14 if end == "dark" else edge + 0.14
            for i, c in enumerate(pal):
                L, C, h = (float(v) for v in plch[i])
                if c in ramp_cols or c == contour or L < 0.3 or (end == "dark" and L > edge - _MIN_STEP) or \
                        (end == "light" and L < edge + _MIN_STEP):
                    continue
                if fam is None or ramp_c <= 0.04:  # a neutral ramp continues with neutrals
                    if C > 0.07:
                        continue
                    cost = C / 0.07
                else:
                    if C <= 0.035:  # a grey under a colored material reads as a second ramp
                        continue
                    dh = hue_delta(fam, h)
                    toward_cool = np.sign(dh) == np.sign(hue_delta(fam, COOL_POLE))
                    shading = toward_cool if end == "dark" else not toward_cool
                    if abs(dh) > (_HUE_SHIFTED if shading else _HUE_FAMILY):
                        continue
                    cost = abs(dh) / 35.0 + abs(C - ramp_c) / max(ramp_c, 0.05)
                cost += abs(L - target) / 0.12
                if best is None or cost < best[0]:
                    best = (cost, c)
        if best is None:
            break
        ramp_cols.append(best[1])
    if len(ramp_cols) == len(uniq) and not dropped:
        return list(cols)
    ramp_cols.sort(key=lambda c: float(oklch(np.array(c, float))[0]))
    return [tuple(int(v) for v in c) for c in _resample(ramp_cols, n)]


# --------------------------------------------------------------------------- procedural helpers


def _rng(*parts) -> np.random.Generator:
    return np.random.default_rng(zlib.crc32(":".join(str(p) for p in parts).encode()))


def _scale(w: int, h: int) -> int:
    """Feature scale: 1 for 16 px tiles, 2 for 32 px, ... (art pixels stay screen pixels)."""
    return max(1, min(w, h) // 16)


def _tile_noise(w: int, h: int, cx: int, cy: int, rng: np.random.Generator) -> np.ndarray:
    """Tileable value noise on a w x h torus with cx x cy lattice cells (smoothstep bilinear), 0..1."""
    cx, cy = max(1, cx), max(1, cy)
    g = rng.random((cy, cx))
    ys, xs = np.mgrid[0:h, 0:w].astype(float)
    fx_all, fy_all = xs * cx / w, ys * cy / h
    x0, y0 = fx_all.astype(int) % cx, fy_all.astype(int) % cy
    x1, y1 = (x0 + 1) % cx, (y0 + 1) % cy
    fx, fy = fx_all % 1.0, fy_all % 1.0
    fx, fy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
    top = g[y0, x0] * (1 - fx) + g[y0, x1] * fx
    bot = g[y1, x0] * (1 - fx) + g[y1, x1] * fx
    return top * (1 - fy) + bot * fy


def _poisson(w: int, h: int, r: float, rng: np.random.Generator, limit: int | None = None,
             wrap: bool = True, tries: int = 600) -> list[tuple[int, int]]:
    """Maximal Poisson-disc sample: points at least `r` apart (on the torus when `wrap`).

    Random dart throwing, then every remaining position is tried once in a random order, so the set
    is maximal (no gap where another point would fit) and the density is even.
    """
    pts: list[tuple[int, int]] = []
    r2 = r * r

    def fits(p: tuple[int, int]) -> bool:
        for q in pts:
            dx, dy = abs(p[0] - q[0]), abs(p[1] - q[1])
            if wrap:
                dx, dy = min(dx, w - dx), min(dy, h - dy)
            if dx * dx + dy * dy < r2:
                return False
        return True

    for _ in range(tries):
        if limit is not None and len(pts) >= limit:
            return pts
        p = (int(rng.integers(0, w)), int(rng.integers(0, h)))
        if fits(p):
            pts.append(p)
    for k in rng.permutation(w * h):
        if limit is not None and len(pts) >= limit:
            break
        p = (int(k % w), int(k // w))
        if fits(p):
            pts.append(p)
    return pts


def _neighbors8(a: np.ndarray, wrap: bool) -> np.ndarray:
    if wrap:
        return np.stack([np.roll(np.roll(a, dy, 0), dx, 1) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dx or dy])
    h, w = a.shape
    p = np.pad(a, 1, mode="edge")
    return np.stack([p[1 + dy:1 + dy + h, 1 + dx:1 + dx + w] for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dx or dy])


def _majority(mask: np.ndarray, iters: int = 1, wrap: bool = True) -> np.ndarray:
    """Cellular smoothing of a boolean mask (removes spurs and pinholes)."""
    m = mask.copy()
    for _ in range(iters):
        n = _neighbors8(m.astype(np.int16), wrap).sum(0)
        m = np.where(m, n >= 4, n >= 5)
    return m


def _despeckle(idx: np.ndarray, wrap: bool = True, valid: np.ndarray | None = None) -> np.ndarray:
    """Recolor isolated pixels (no 8-neighbour of the same tone) with their most common neighbour.

    `valid` limits the pass to opaque pixels; transparent neighbours (-1) never win.
    """
    out = idx.copy()
    for _ in range(8):
        nb = _neighbors8(out, wrap)
        lonely = ~(nb == out[None]).any(0)
        if valid is not None:
            lonely &= valid
        pts = np.argwhere(lonely)
        if not len(pts):
            break
        for y, x in pts:
            vals = nb[:, y, x]
            vals = vals[vals >= 0]
            if len(vals):
                u, c = np.unique(vals, return_counts=True)
                out[y, x] = u[np.argmax(c)]
    return out


def _stamp(idx: np.ndarray, x: int, y: int, rows, wrap: bool = True, shift: int = 0) -> None:
    """Paint a stamp ('.' = keep, digit = tone index + `shift`, clamped at 0) at top-left (x, y)."""
    h, w = idx.shape
    for dy, row in enumerate(rows):
        for dx, ch in enumerate(row):
            if ch == ".":
                continue
            yy, xx = y + dy, x + dx
            if wrap:
                yy, xx = yy % h, xx % w
            elif not (0 <= yy < h and 0 <= xx < w):
                continue
            idx[yy, xx] = max(0, int(ch) + shift)


def _pick(*parts) -> float:
    """A deterministic number in [0, 1) for a feature (independent of how many features came before)."""
    return (zlib.crc32(":".join(str(p) for p in parts).encode()) % 1000003) / 1000003.0


_BAND = 1  # features reaching within this many px of an edge are shared by every variant


def _feature_points(tag: str, variant: int, w: int, h: int, r: float, extent: tuple[int, int, int, int],
                    limit: int | None = None) -> list[tuple[int, int]]:
    """Poisson-disc feature positions for `variant`, mutually seamless with every other variant.

    `extent` is the feature's footprint `(x0, y0, x1, y1)` relative to its point. Features whose
    footprint comes within `_BAND` px of a tile edge are taken from variant 0 for every variant, so all
    variants share their borders and can sit next to each other in any order; only features wholly
    inside come from the variant's own seed.
    """
    base = _poisson(w, h, r, _rng(tag, 0, w, h), limit=limit)
    if variant == 0:
        return base

    def inside(p: tuple[int, int]) -> bool:
        x, y = p
        return (x + extent[0] >= _BAND and x + extent[2] <= w - 1 - _BAND
                and y + extent[1] >= _BAND and y + extent[3] <= h - 1 - _BAND)

    pts = [p for p in base if not inside(p)]
    n_inner = len(base) - len(pts)
    rng = _rng(tag, variant, w, h)
    r2 = r * r
    added = 0
    for _ in range(2500):
        if limit is not None and added >= max(n_inner, 1) and len(pts) >= limit:
            break
        p = (int(rng.integers(0, w)), int(rng.integers(0, h)))
        if not inside(p):
            continue
        if all(min(abs(p[0] - q[0]), w - abs(p[0] - q[0])) ** 2 + min(abs(p[1] - q[1]), h - abs(p[1] - q[1])) ** 2 >= r2
               for q in pts):
            pts.append(p)
            added += 1
    return pts


def _patches(w: int, h: int, tag: str, variant: int, spacing: float, radius: float,
             squash: float = 1.0, jitter: float = 0.35) -> np.ndarray:
    """Isolated soft blobs spread evenly on the torus (no bands, no tile-sized masses).

    Blob positions follow :func:`_feature_points`, so every variant shares the blobs at its borders.
    """
    ys, xs = np.mgrid[0:h, 0:w].astype(float)
    m = np.zeros((h, w), bool)
    wob = _tile_noise(w, h, max(2, w // 3), max(2, h // 3), _rng(tag, "wob", w, h))
    ex = int(np.ceil(radius * 1.2 * (1 + jitter))) + 1
    ey = int(np.ceil(radius * 1.2 * (1 + jitter) / squash)) + 1
    for (cx, cy) in _feature_points(tag, variant, w, h, spacing, (-ex, -ey, ex, ey)):
        r = radius * (0.8 + 0.4 * _pick(tag, "r", cx, cy))
        dx = (xs - cx + w / 2) % w - w / 2
        dy = ((ys - cy + h / 2) % h - h / 2) * squash
        m |= np.sqrt(dx * dx + dy * dy) / r + (wob - 0.5) * 2 * jitter < 1.0
    return _majority(m, 1)


def _voronoi(w: int, h: int, pts: list[tuple[int, int]]) -> tuple[np.ndarray, np.ndarray]:
    """Rounded-square Voronoi cells on the torus: (cell label, gap to the second-nearest site)."""
    ys, xs = np.mgrid[0:h, 0:w]
    best = np.full((h, w), 1e9)
    second = np.full((h, w), 1e9)
    lab = np.zeros((h, w), int)
    for i, (px, py) in enumerate(pts):
        dx = np.abs(xs - px)
        dx = np.minimum(dx, w - dx)
        dy = np.abs(ys - py)
        dy = np.minimum(dy, h - dy)
        d = np.maximum(dx, dy) * 0.55 + (dx + dy) * 0.45
        upd = d < best
        second = np.where(upd, best, np.minimum(second, d))
        lab = np.where(upd, i, lab)
        best = np.where(upd, d, best)
    return lab, second - best


def _longest_run(m: np.ndarray) -> int:
    """Longest horizontal run of True in a boolean map, wrapping around."""
    best = 0
    for row in m:
        if row.all():
            return len(row)
        r = np.concatenate([row, row])
        run = 0
        for v in r:
            run = run + 1 if v else 0
            best = max(best, run)
    return min(best, m.shape[1])


def _relax(w: int, h: int, pts: list[tuple[int, int]], iters: int) -> list[tuple[int, int]]:
    """Lloyd relaxation on the torus: move each site to its cell's centroid (more even stone sizes)."""
    ys, xs = np.mgrid[0:h, 0:w]
    for _ in range(iters):
        lab, _gap = _voronoi(w, h, pts)
        new = []
        for i, (px, py) in enumerate(pts):
            m = lab == i
            if not m.any():
                new.append((px, py))
                continue
            dx = ((xs[m] - px + w / 2) % w - w / 2).mean()
            dy = ((ys[m] - py + h / 2) % h - h / 2).mean()
            new.append((int(round(px + dx)) % w, int(round(py + dy)) % h))
        pts = list(dict.fromkeys(new))
    return pts


def _render(idx: np.ndarray, colors: list[RGBA]) -> Image.Image:
    """Index map -> RGBA image; index -1 is transparent."""
    lut = np.array([c for c in colors] + [(0, 0, 0, 0)], dtype=np.uint8)
    return Image.fromarray(lut[np.where(idx < 0, len(colors), idx)], "RGBA")


def _canvas(w: int, h: int) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    return im, ImageDraw.Draw(im)


# --------------------------------------------------------------------------- weighted variants

# Organic terrain ships weighted variants: mostly calm tiles (the material and a few low-contrast marks),
# some light ones (a tuft, a pebble) and a few feature tiles (flowers, a rock, a glint). Mixed by weight
# a large area reads as one surface; a lattice appears only when every tile carries the same busy marks.
VARIANT_CLASSES = ("calm", "light", "feature")
CLASS_WEIGHTS = {"calm": 0.60, "light": 0.25, "feature": 0.15}
_CLASS_CYCLE = ("calm", "light", "feature", "calm", "calm", "light", "calm", "feature")
# Kinds whose variants are classed (the others' variants are equally likely).
WEIGHTED_KINDS = ("grass", "dirt", "water", "ground_fill", "cobble", "scifi_panel", "iso_grass", "iso_paving")


def variant_class(kind: str, variant: int) -> str | None:
    """``"calm"``, ``"light"`` or ``"feature"`` for a weighted kind's variant (None for other kinds).

    Variant 0 is calm, 1 light, 2 feature, then calm, calm, light, calm, feature, and the cycle of eight
    repeats, so any first N variants keep roughly the 60/25/15 mix.
    """
    if kind not in WEIGHTED_KINDS:
        return None
    return _CLASS_CYCLE[int(variant) % len(_CLASS_CYCLE)]


def variant_weights(kind: str, variants: int, start: int = 0) -> list[float]:
    """Relative probabilities (summing to 1) for variants `start` .. `start + variants - 1` of `kind`.

    Weighted kinds share each class's weight (calm 0.60, light 0.25, feature 0.15) among the variants of
    that class in the set; other kinds get equal weights. Godot TileSets and Tiled wang sets take these
    as tile probabilities.
    """
    n = max(1, int(variants))
    classes = [variant_class(kind, start + k) for k in range(n)]
    if classes[0] is None:
        return [round(1.0 / n, 4)] * n
    raw = [CLASS_WEIGHTS[c] / classes.count(c) for c in classes]
    tot = sum(raw)
    return [round(r / tot, 4) for r in raw]


# Default number of interchangeable variants a weighted terrain ships with (autotile interior tiles,
# starter TileSets): two full cycles of calm / light / feature would be 16; 8 keeps every class twice.
TERRAIN_VARIANTS = 8
# `tile_lattice` acceptance: excess autocorrelation at the tile period of a weighted random field.
LATTICE_MAX = 0.2


def mixed_field(images: list[Image.Image], weights: list[float] | None = None, cols: int = 16, rows: int = 10,
                seed: int = 0) -> Image.Image:
    """A `cols` x `rows` field of interchangeable variant tiles picked at random by `weights` (what an
    engine's random scatter paints), for review sheets and :func:`tile_lattice`."""
    if not images:
        raise InputError("mixed_field needs at least one tile image", param="images")
    w, h = images[0].size
    p = np.array(weights if weights else [1.0] * len(images), float)
    p = p / p.sum()
    pick = np.random.default_rng(7001 + int(seed)).choice(len(images), size=(rows, cols), p=p)
    out = Image.new("RGBA", (cols * w, rows * h))
    for r in range(rows):
        for c in range(cols):
            out.paste(images[int(pick[r, c])], (c * w, r * h))
    return out


def tile_lattice(images: list[Image.Image], weights: list[float] | None = None, cols: int = 16, rows: int = 10,
                 seeds: int = 4, limit: float = LATTICE_MAX) -> dict:
    """Measure section 1.2 T2 ("no visible grid") for a set of interchangeable variants.

    Builds `seeds` random weighted fields of `cols` x `rows` tiles, takes their OKLab lightness and its
    circular autocorrelation, and reports how much stronger the correlation is at a shift of exactly one
    tile than at half a tile (straight and diagonal), i.e. the repetition the tiling adds on top of the
    material's own pattern: a brick course or ashlar block that repeats every half tile scores ~0, a set
    whose variants put their marks in the same places scores 0.5 and up. ``lattice`` is the worse axis,
    averaged over the fields; ``pass`` is ``lattice <= limit``.
    """
    from .ramps import oklab

    if not images:
        raise InputError("tile_lattice needs at least one tile image", param="images")
    w, h = images[0].size
    per_seed = []
    for sd in range(max(1, int(seeds))):
        f = np.asarray(mixed_field(images, weights, cols, rows, sd).convert("RGB")).astype(float)
        L = oklab(f.reshape(-1, 3)).reshape(f.shape)[..., 0]
        z = L - L.mean()
        F = np.fft.fft2(z)
        ac = np.real(np.fft.ifft2(F * np.conj(F)))
        if ac[0, 0] <= 1e-12:
            per_seed.append((0.0, 0.0, 0.0))
            continue
        ac /= ac[0, 0]
        H, W = ac.shape
        hx, hy = w // 2, h // 2
        ref_x = max(0.0, ac[0, hx], ac[hy, hx], ac[hy, (W - hx) % W])
        ref_y = max(0.0, ac[hy, 0], ac[hy, hx], ac[hy, (W - hx) % W])
        ex, ey = ac[0, w % W] - ref_x, ac[h % H, 0] - ref_y
        per_seed.append((max(ex, ey), float(ac[0, w % W]), float(ac[h % H, 0])))
    m = np.array(per_seed).mean(0)
    lat = round(float(max(0.0, m[0])), 4)
    return {"lattice": lat, "period_corr": [round(float(m[1]), 4), round(float(m[2]), 4)],
            "tiles": [cols, rows], "variants": len(images), "limit": limit, "pass": bool(lat <= limit)}


# --------------------------------------------------------------------------- macro-torus feature sites

_CELL_ORDER = (0, 10, 5, 15, 2, 8, 7, 13, 1, 11, 4, 14, 3, 9, 6, 12)


def _poisson_grid(w: int, h: int, r: float, rng: np.random.Generator) -> list[tuple[int, int]]:
    """Maximal Poisson-disc sites on a w x h torus by random sequential adsorption (vectorised stamping)."""
    k = int(np.ceil(r))
    oy, ox = np.mgrid[-k:k + 1, -k:k + 1]
    disc = ox * ox + oy * oy < r * r
    dy, dx = oy[disc], ox[disc]
    forb = np.zeros((h, w), bool)
    pts: list[tuple[int, int]] = []
    for c in rng.permutation(w * h):
        x, y = int(c % w), int(c // w)
        if forb[y, x]:
            continue
        pts.append((x, y))
        forb[(y + dy) % h, (x + dx) % w] = True
    return pts


_MACRO_CACHE: dict[tuple, list[tuple[int, int]]] = {}


def _macro_sites(tag: str, variant: int, w: int, h: int, r: float) -> list[tuple[int, int]]:
    """Feature sites of `variant`: its cell of a 4x4-tile macro torus of Poisson-disc sites.

    The 16 variants of one macro torus are 16 different cuts of one evenly spread field, so their feature
    counts and positions differ (none repeats a template), while each cut keeps the field's spacing. The
    order is a deterministic shuffle so a caller taking the first N sites gets a spread-out subset.
    """
    group, c = divmod(int(variant), 16)
    key = (tag, group, w, h, round(r, 3))
    if key not in _MACRO_CACHE:
        _MACRO_CACHE[key] = _poisson_grid(4 * w, 4 * h, r, _rng(tag, "macro", group, w, h, r))
    cell = _CELL_ORDER[c]
    cx, cy = (cell % 4) * w, (cell // 4) * h
    pts = [(x - cx, y - cy) for (x, y) in _MACRO_CACHE[key] if cx <= x < cx + w and cy <= y < cy + h]
    pts.sort(key=lambda p: _pick(tag, "order", variant, *p))
    return pts


# Stamp characters: digits are tones of the material ramp, letters accent colors appended after it.
_TONE = {str(i): i for i in range(10)}
_TONE.update({"a": 5, "b": 6, "c": 7, "d": 8})


def _place(idx: np.ndarray, occ: np.ndarray, sites, stamps, n: int, margin: int, tag: str, variant: int,
           gap: int = 1, draw: bool = True) -> list[tuple[int, int, int]]:
    """Stamp up to `n` features at `sites`, each wholly inside the tile (`margin` px from every edge) and at
    least `gap` px from features placed before (`occ`). Returns the `(x0, y0, stamp index)` placed."""
    h, w = idx.shape
    out: list[tuple[int, int, int]] = []
    for (x, y) in sites:
        if len(out) >= n:
            break
        si = int(_pick(tag, "stamp", variant, x, y) * len(stamps))
        if len(out) < len(stamps):  # no stamp twice in one tile while others are unused (P2, no self-repeat)
            while any(si == o[2] for o in out):
                si = (si + 1) % len(stamps)
        st = stamps[si]
        sh, sw = len(st), max(len(r) for r in st)
        x0, y0 = x - sw // 2, y - sh // 2
        if x0 < margin or y0 < margin or x0 + sw > w - margin or y0 + sh > h - margin:
            continue
        foot = np.array([[ch != "." for ch in row.ljust(sw, ".")] for row in st])
        a0, b0 = max(0, y0 - gap), max(0, x0 - gap)
        if occ[a0:y0 + sh + gap, b0:x0 + sw + gap].any():
            continue
        if draw:
            for dy, row in enumerate(st):
                for dx, ch in enumerate(row):
                    if ch != ".":
                        idx[y0 + dy, x0 + dx] = _TONE[ch]
        occ[y0:y0 + sh, x0:x0 + sw] |= foot
        out.append((x0, y0, si))
    return out


def _count(cls: str, table: dict[str, tuple[int, int]], tag: str, variant: int, area: float) -> int:
    """How many features of one layer a variant of class `cls` carries (scaled by the tile's area)."""
    lo, hi = table.get(cls, (0, 0))
    n = lo + int(_pick(tag, "count", variant) * (hi - lo + 1))
    return int(round(n * area))


def _area(w: int, h: int) -> tuple[int, float]:
    """(stamp scale, area factor): 16 px tiles use the small stamps, 32 px and up the detailed ones."""
    if _scale(w, h) == 1:
        return 1, (w * h) / 256.0
    return 2, (w * h) / 1024.0


# --------------------------------------------------------------------------- top-down terrain
#
# Stamps: digits are tone indices into the material's 5-tone ramp (0 darkest .. 4 lightest), letters
# accent colors, '.' keeps the pixel. Stamps avoid 2x2 checkers (they read as dither, P3).

_GRASS = {
    1: {  # 16 px
        "mark": (["1", "1"], ["1.1", "1.1"], ["1.", "11"], [".1", "11"]),
        "lite": (["3", "3"], ["3.3", "3.3"]),
        "tuft": (["3.3.3", "3.3.3", "33333", ".111."], ["3..3", "3.33", "333.", "11.."], ["3.3", "333", "11."]),
        "flower": (["aa...", "aa.aa", "11.aa", "...11"], ["aa..", "aa..", "11aa", "..aa", "..11"]),
    },
    2: {  # 32 px and up: the same features drawn with twice the detail, not twice the pixel size
        "mark": (["1", "1", "1"], ["1.1", "1.1", "1.."], ["1.", "1.", "11"], [".1.", "11.", "1.."]),
        "lite": (["3", "3", "3"], ["3.3", "3.3", "..3"]),
        "tuft": (["3.......3", "33..3..33", ".3..3..3.", ".33.3.33.", "..33333..", "..11111.."],
                 ["3..3...", "33.3..3", ".3333.3", "..33333", "..1111."],
                 ["3.3.3", "3.3.3", "33333", ".111."]),
        "flower": ([".aa......", "abba..aa.", ".aa..abba", ".1....aa.", ".1....1..", "......1.."],
                   [".aa..", "abba.", "abba.", ".aa..", ".11..", "..1.."]),
    },
}


def _tidy(idx: np.ndarray, base: int, min_px: int = 4) -> np.ndarray:
    """Fold any tone a tile uses on fewer than `min_px` pixels into its neighbour toward `base` (an accent
    into the one before it, the first accent into the light ramp tone): no color is a 1-3 px speck (P7)."""
    while True:
        vals, cnt = np.unique(idx[idx >= 0], return_counts=True)
        rare = [int(v) for v, c in zip(vals, cnt) if v != base and c < min_px]
        if not rare:
            return idx
        v = rare[0]
        idx[idx == v] = (v - 1 if v > 5 else 3) if v >= 5 else (v + 1 if v < base else v - 1)


def _scatter(idx: np.ndarray, kind: str, variant: int, stamps: dict, layers) -> np.ndarray:
    """Place a weighted variant's features layer by layer (first layers win the space).

    Each layer is ``(name, site spacing, {class: (min, max) count per 16x16 area}, margin, area boost at 32
    px)``; sites come from the variant's cell of the layer's macro torus (:func:`_macro_sites`).
    """
    h, w = idx.shape
    s, area = _area(w, h)
    cls = variant_class(kind, variant) or "calm"
    occ = np.zeros((h, w), bool)
    t = f"{kind}.{w}x{h}"
    for name, spacing, table, margin, boost in layers:
        n = _count(cls, table, t + name, variant, area * (boost if s > 1 else 1.0))
        if n:
            _place(idx, occ, _macro_sites(t + "." + name, variant, w, h, spacing * s), stamps[s][name], n, margin,
                   t + name, variant)
    return idx


def _grass_idx(w: int, h: int, variant: int, kind: str = "grass") -> np.ndarray:
    """Calm grass with sparse blade marks; light variants add a tuft, feature variants flowers."""
    idx = np.full((h, w), 2, dtype=int)
    _scatter(idx, kind, variant, _GRASS, (
        ("flower", 6.0, {"feature": (1, 1)}, 1, 1.0),
        ("tuft", 6.0, {"light": (1, 2), "feature": (0, 1)}, 1, 1.5),
        ("mark", 4.0, {"calm": (2, 3), "light": (1, 2), "feature": (1, 2)}, 1, 2.5),
        ("lite", 5.0, {"calm": (1, 2), "light": (0, 1), "feature": (0, 1)}, 1, 2.0),
    ))
    return _tidy(idx, 2)


def _flower_colors(pal: "_Pal", variant: int) -> list[RGBA]:
    """Petal and heart colors of a grass feature tile: white daisies, then yellow, then red flowers."""
    cyc = len(_CLASS_CYCLE)
    nth = 2 * (int(variant) // cyc) + (0 if int(variant) % cyc <= 2 else 1)
    petal_mat = ("bone", "gold", "blood")[nth % 3]
    petals = pal.ramp(petal_mat, 4)
    heart = pal.ramp("flame", 4)[2] if petal_mat == "gold" else pal.ramp("gold", 4)[2]
    return [petals[-1], heart]


def make_grass(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Seamless grass on the foliage ramp: a calm field with sparse blade marks (calm variants), a tuft
    (light) or a few flowers (feature). Variants never share their marks, so a mixed field has no grid."""
    w, h = size
    pal = _Pal(palette_path)
    return _render(_grass_idx(w, h, variant), list(pal.ramp("foliage", 5)) + _flower_colors(pal, variant))


_DIRT = {
    1: {
        "mark": (["11"], ["1", "1"], ["1.", "11"], ["11.", ".11"]),
        "pebble": (["33", "11"], ["33.", "331", ".11"], [".33", "311"]),
        "rock": ([".33.", "3443", "3311", ".00."], [".333.", "34431", "33311", ".000."]),
        "crack": (["11..", ".111"], ["1..", "11.", ".11"]),
    },
    2: {
        "mark": (["11", "1."], ["111"], ["1.", "11", ".1"], ["11.", ".11"]),
        "pebble": ([".33", "331", "11."], ["33.", "3441", ".11."], ["33", "11"]),
        "rock": (["..333..", ".34443.", "3344331", "3333111", ".11111.", "..000.."],
                 [".333...", "344431.", "3443311", ".333111", "..0000."]),
        "crack": (["11....", ".111..", "...111", "....11"], ["1...", "11..", ".11.", "..11"]),
    },
}


def _dirt_idx(w: int, h: int, variant: int, kind: str = "dirt") -> np.ndarray:
    """Packed earth (base tone 2): dark dents everywhere, a lit pebble or two on light tiles, a rock or a
    crack on feature tiles."""
    idx = np.full((h, w), 2, dtype=int)
    _scatter(idx, kind, variant, _DIRT, (
        ("rock", 7.0, {"feature": (1, 1)}, 1, 1.0),
        ("crack", 6.0, {"feature": (0, 1)}, 1, 1.0),
        ("pebble", 5.0, {"calm": (0, 1), "light": (1, 2), "feature": (0, 1)}, 1, 2.0),
        ("mark", 4.0, {"calm": (2, 3), "light": (1, 2), "feature": (1, 2)}, 1, 2.5),
    ))
    return _tidy(idx, 2)


def make_dirt(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Seamless packed earth (earth ramp): calm dents, a lit pebble on light tiles, a rock on feature tiles."""
    w, h = size
    return _render(_dirt_idx(w, h, variant), _Pal(palette_path).ramp("earth", 5))


_WATER = {
    1: {
        "crest": (["333"], ["3333"], [".33", "33."]),
        "ripple": (["11"], ["111"]),
        "glint": (["44", "33"], [".44", "33."]),
    },
    2: {
        "crest": (["..3333", "3333.."], [".3333.", "33..33"], ["3333..", "..3333"]),
        "ripple": (["111"], ["1111"], ["111..", "..111"]),
        "glint": ([".44.", "4433", ".33."], ["44.", "433", ".33"]),
    },
}


def _water_idx(w: int, h: int, variant: int, frame: int, kind: str = "water") -> np.ndarray:
    """Calm water (base tone 2) with sparse crests, dark ripples, a glint on feature tiles. Crests drift one
    pixel left or right on the second frame; they sit 1 px inside the tile so the drift stays in it."""
    idx = np.full((h, w), 2, dtype=int)
    s, area = _area(w, h)
    st = _WATER[s]
    cls = variant_class(kind, variant) or "calm"
    occ = np.zeros((h, w), bool)
    t = f"{kind}.{w}x{h}"
    _place(idx, occ, _macro_sites(t + ".glint", variant, w, h, 6.0 * s), st["glint"],
           _count(cls, {"feature": (1, 1)}, t + "g", variant, 1.0), 1, t + "g", variant)
    placed = _place(idx, occ, _macro_sites(t + ".crest", variant, w, h, 5.0 * s), st["crest"],
                    _count(cls, {"calm": (1, 1), "light": (2, 2), "feature": (1, 2)}, t + "c", variant,
                           area * (2.0 if s > 1 else 1.0)), 1, t + "c", variant, draw=False)
    if not any(sum(ch != "." for r in st["crest"][si] for ch in r) >= 4 for _, _, si in placed):
        # every tile animates: when no site took a crest of 4+ px (a 3 px one is folded away as a speck),
        # one goes where the variant's own hash puts it (frame 2 must differ from frame 1, A5)
        big = [i for i, c in enumerate(st["crest"]) if sum(ch != "." for r in c for ch in r) >= 4]
        cand = [(x, y) for y in range(h) for x in range(w)]
        cand.sort(key=lambda q: _pick(t, "crest.fallback", variant, *q))
        for (x0, y0, si) in _place(idx, occ, cand, [st["crest"][i] for i in big], 1, 1, t + "c.fallback",
                                   variant, draw=False):
            placed.append((x0, y0, big[si]))
    for (x0, y0, si) in placed:
        drift = (1 if _pick(t, "drift", variant, x0, y0) < 0.5 else -1) if frame % 2 else 0
        cw = max(len(r) for r in st["crest"][si])
        if x0 + drift < 1 or x0 + cw + drift > w - 1:  # drift away from the border, never onto it
            drift = -drift
        for dy, row in enumerate(st["crest"][si]):
            for dx, ch in enumerate(row):
                if ch != ".":
                    idx[y0 + dy, x0 + dx + drift] = _TONE[ch]
    _place(idx, occ, _macro_sites(t + ".ripple", variant, w, h, 4.5 * s), st["ripple"],
           _count(cls, {"calm": (1, 2), "light": (0, 1), "feature": (1, 1)}, t + "r", variant,
                  area * (2.0 if s > 1 else 1.0)), 1, t + "r", variant)
    return _tidy(idx, 2)


def make_water(palette_path=None, frame: int = 0, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Seamless water (water ramp): a calm surface with sparse wave crests that drift 1px between the two
    frames, dark ripples, and a glint on feature tiles."""
    w, h = size
    cols = list(_Pal(palette_path).ramp("water", 5))
    if cols[3] == cols[2]:
        # a short water ramp (2 colors): the crests take the nearest tone that differs from the calm surface,
        # so they still show and still drift between the frames
        cols[3] = next((cols[i] for i in (4, 1, 0) if cols[i] != cols[2]), cols[3])
    return _render(_water_idx(w, h, variant, frame), cols)


def _cobble_idx(w: int, h: int, variant: int) -> np.ndarray:
    s = _scale(w, h)
    # Of a few stone layouts (shared by every variant) keep the one whose mortar does not run along the
    # tile border: a mortar line on one side of the wrap reads as a grid line when tiled.
    best = None
    for attempt in range(12 if s == 1 else 6):
        rng = _rng("cobble", 0, w, h) if attempt == 0 else _rng("cobble", 0, w, h, attempt)
        if s == 1:  # 16 px: a loose dart-thrown layout; a maximal or relaxed one packs into rows
            cand = []
            for _ in range(300):
                p = (int(rng.integers(0, w)), int(rng.integers(0, h)))
                if all(min(abs(p[0] - q[0]), w - abs(p[0] - q[0])) ** 2 + min(abs(p[1] - q[1]), h - abs(p[1] - q[1])) ** 2
                       >= (5.6 * s) ** 2 for q in cand):
                    cand.append(p)
        else:
            cand = _relax(w, h, _poisson(w, h, 5.6 * s, rng), 2)
        lab_c, gap_c = _voronoi(w, h, cand)
        m = gap_c < 1.0 * s
        if s == 1:  # the border should cut through stones, and no mortar line may run straight across
            score = max(float((m[:, 0] | m[:, -1]).mean()), float((m[0, :] | m[-1, :]).mean()))
            score += 1.5 * max(_longest_run(m) / w, _longest_run(m.T) / h)
        else:  # no one-sided mortar line at the wrap
            score = max(float((m[:, 0] ^ m[:, -1]).mean()), float((m[0, :] ^ m[-1, :]).mean()))
        if best is None or score < best[0] - 1e-9:
            best = (score, cand, lab_c, gap_c)
        if s > 1 and score <= 0.1:
            break
    _, pts, lab, gap = best
    mortar = gap < 1.0 * s
    band = np.zeros((h, w), bool)
    band[:_BAND, :] = band[-_BAND:, :] = True
    band[:, :_BAND] = band[:, -_BAND:] = True
    touches = {int(v) for v in np.unique(lab[band & ~mortar])}
    choices = (2, 2, 1, 2)
    tone = np.array([choices[(int(_pick("cobble.tone", px, py) * len(choices)) + (0 if i in touches else variant)) % len(choices)]
                     for i, (px, py) in enumerate(pts)])
    # Each stone is a low dome lit from the top-left: light face, base, shaded face, then rims.
    ys, xs = np.mgrid[0:h, 0:w]
    site = np.array(pts)
    dx = (xs - site[lab, 0] + w / 2) % w - w / 2
    dy = (ys - site[lab, 1] + h / 2) % h - h / 2
    reach = 2.8 * s
    light = -(dx + dy) / (reach * 1.414)
    idx = tone[lab].copy()
    if s > 1:  # 16 px stones are too small for a dome: rims alone carry the light there
        idx = np.where(light > 0.45, np.minimum(idx + 1, 3), idx)
        idx = np.where(light < -0.55, np.maximum(idx - 1, 1), idx)
    up_left = np.zeros_like(mortar)
    down_right = np.zeros_like(mortar)
    for k in range(1, s + 1):
        up_left |= np.roll(np.roll(mortar, k, 0), k, 1) | np.roll(mortar, k, 0) | np.roll(mortar, k, 1)
        down_right |= np.roll(np.roll(mortar, -k, 0), -k, 1) | np.roll(mortar, -k, 0) | np.roll(mortar, -k, 1)
    idx = np.where(up_left & ~down_right, np.minimum(tone[lab] + (2 if s > 1 else 1), 4), idx)
    idx = np.where(down_right & ~up_left, np.maximum(tone[lab] - 1, 1) if s == 1 else 1, idx)
    idx = np.where(mortar, 0, idx)
    if variant:
        # Variants differ inside the stones, away from the shared border: re-toned inner stones and a
        # couple of hairline cracks on flat stone faces.
        flat = ~mortar & ~up_left & ~down_right
        flat[:_BAND + 1, :] = flat[-_BAND - 1:, :] = False
        flat[:, :_BAND + 1] = flat[:, -_BAND - 1:] = False
        spots = [(int(x), int(y)) for y, x in np.argwhere(flat)]
        spots.sort(key=lambda p: _pick("cobble.crack", variant, *p))
        used: list[tuple[int, int]] = []
        for (cx, cy) in spots:
            if len(used) >= 2:
                break
            if any(abs(cx - ux) + abs(cy - uy) < 5 for ux, uy in used):
                continue
            dx2 = 1 if _pick("cobble.dir", variant, cx, cy) < 0.5 else -1
            if 0 <= cx + dx2 < w and cy + 1 < h and flat[cy + 1, cx + dx2]:
                idx[cy, cx] = 1
                idx[cy + 1, cx + dx2] = 1
                used.append((cx, cy))
    return _despeckle(idx)


def make_cobble(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Seamless cobblestones: rounded stones in dark mortar, each lit from the top-left (stone ramp)."""
    w, h = size
    return _render(_cobble_idx(w, h, variant), _Pal(palette_path).ramp("stone", 5))


def _brick_idx(w: int, h: int, variant: int, bw: int | None = None, bh: int | None = None) -> np.ndarray:
    s = _scale(w, h)
    bw = bw or 8 * s
    bh = bh or 4 * s
    idx = np.zeros((h, w), int)
    for r in range(-(-h // bh)):
        off = (bw // 2) * (r % 2)
        for c in range(-1, w // bw + 1):
            x0 = c * bw + off
            inner = x0 >= _BAND and x0 + bw - 2 <= w - 1 - _BAND and r * bh >= _BAND and r * bh + bh - 2 <= h - 1 - _BAND
            v = variant if inner else 0
            key = (x0 % w, r)
            base = (2, 2, 1, 2, 3)[(int(_pick("brick.tone", *key) * 5) + v) % 5]
            for y in range(r * bh, min(h, r * bh + bh - 1)):
                for x in range(x0, x0 + bw - 1):
                    t = base
                    if y == r * bh:
                        t = min(4, base + 1)
                    elif x == x0 + bw - 2 or y == r * bh + bh - 2:
                        t = max(1, base - 1)
                    idx[y, x % w] = t
            if _pick("brick.chip", v, *key) < 0.25:  # a chipped bottom corner
                cx = x0 + (bw - 2 if _pick("brick.side", v, *key) < 0.5 else 0)
                cy = min(h - 1, r * bh + bh - 2)
                idx[cy, cx % w] = 0
                idx[cy, (cx + (1 if cx == x0 else -1)) % w] = 0
            if s > 1:  # 32 px and up: pitted faces (a flat 15x5 face would read as an upscaled 16 px brick)
                for m in range(2 + int(_pick("brick.pits", v, *key) * 2)):
                    px = x0 + 2 + int(_pick("brick.px", v, m, *key) * (bw - 6))
                    py = r * bh + 2 + int(_pick("brick.py", v, m, *key) * max(1, bh - 5))
                    if py < h - 1:
                        t0 = idx[py, px % w]
                        idx[py, px % w] = max(1, t0 - 1)
                        idx[py, (px + 1) % w] = max(1, t0 - 1)
                        idx[min(h - 1, py + 1), (px + 1) % w] = min(4, t0 + 1) if m % 2 else max(1, t0 - 1)
    if s > 1:  # courses start half a course down, so the tile border cuts brick faces, not a mortar line
        idx = np.roll(idx, bh // 2, axis=0)
    return _despeckle(idx)


def make_brick(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Seamless running-bond brick: 8x4 bricks (16x8 at 32 px), lit top edges, varied faces, chips.

    Sizes that are multiples of 8 (width) and 4 (height) tile cleanly.
    """
    w, h = size
    return _render(_brick_idx(w, h, variant), _Pal(palette_path).ramp("brick", 5))


# --------------------------------------------------------------------------- side-view pieces


_FILL = {
    1: {
        "mark": (["00"], ["000"], ["00.", ".00"]),
        "stone": (["33", "00"], [".33", "322", "00."]),
        "rock": ([".332.", "33322", ".000."], ["..33.", ".3322", "33220", ".000."]),
        "root": (["00..", ".000", "...0"], ["..00", "000.", "0..."]),
    },
    2: {
        "mark": (["000"], ["0000"], ["000..", "..000"], ["00", ".0"]),
        "stone": ([".33", "3322", "000."], ["332", "322", "000"], [".332.", "33322", ".000."]),
        "rock": (["..3332..", ".333322.", "33332220", "22222200", ".000000."],
                 ["..332...", ".33322..", "3333220.", ".2222200", "..0000.."]),
        "root": (["00......", ".000....", "...000..", ".....000", ".......0"],
                 ["......00", "....000.", "..000...", "000.....", "0......."]),
    },
}


def _ground_fill_idx(w: int, h: int, variant: int) -> np.ndarray:
    """Underground earth (base tone 1 of the earth ramp, darker than top-down dirt so the grass lip pops):
    dark strata dashes, small lit stones on light tiles, a buried rock or a root on feature tiles."""
    idx = np.full((h, w), 1, dtype=int)
    _scatter(idx, "ground_fill", variant, _FILL, (
        ("rock", 7.0, {"feature": (1, 1)}, 1, 1.0),
        ("root", 6.0, {"feature": (0, 1)}, 1, 1.0),
        ("stone", 5.0, {"calm": (0, 1), "light": (1, 2)}, 1, 1.0),
        ("mark", 4.0, {"calm": (2, 3), "light": (1, 2), "feature": (1, 2)}, 1, 2.5),
    ))
    return _tidy(idx, 1)


def make_ground_fill(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Side-view earth that fills under `ground_top` (seamless on both axes)."""
    w, h = size
    return _render(_ground_fill_idx(w, h, variant), _Pal(palette_path).ramp("earth", 5))


def make_ground_top(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Side-view ground surface: blade tips, a lit grass lip with hanging tufts, earth below.

    Seamless left/right; its bottom rows continue straight into `ground_fill` of the same variant.
    """
    w, h = size
    s = _scale(w, h)
    pal = _Pal(palette_path)
    earth = list(pal.ramp("earth", 5))
    leaf = list(pal.ramp("foliage", 5))
    cols = earth + leaf  # 0-4 earth, 5-9 foliage
    rng = _rng("ground_top", 0, w, h)  # the lip outline is shared, so every variant tiles with the others
    idx = _ground_fill_idx(w, h, variant).copy()
    lip = 2 * s
    depth = 3 * s
    wob = _tile_noise(w, 1, max(2, w // 4), 1, rng)[0]
    bottom = lip + depth + np.round(wob * 1.6 * s).astype(int)
    for (x, _y) in _poisson(w, 1, 3.5 * s, rng, wrap=True):
        bottom[x] += s
        bottom[(x + 1) % w] += s
    for x in range(w):
        idx[:lip, x] = -1
        idx[lip, x] = 9
        idx[lip + 1:lip + 1 + s, x] = 8
        idx[lip + 1 + s:bottom[x], x] = 7
        idx[bottom[x] - 1, x] = 6
        if bottom[x] < h:
            idx[bottom[x], x] = 0  # the lip's shadow on the earth
    # Blade tips standing above the lip: 1-2 px blades, the taller ones with a leaning partner.
    lo_x, hi_x = _BAND + 2, w - 3 - _BAND  # a blade and its leaning partner stay off the edge columns
    every = [x for (x, _y) in _poisson(w, 1, 2.6 * s, rng)]
    blades = [x for x in every if not lo_x <= x <= hi_x]
    if variant:
        inner = _rng("ground_top.blades", variant, w, h)
        for _ in range(400):
            x = int(inner.integers(lo_x, hi_x + 1))
            if all(min(abs(x - q), w - abs(x - q)) >= 2.6 * s for q in blades):
                blades.append(x)
    else:
        blades = every
    for x in blades:
        v = variant if lo_x <= x <= hi_x else 0
        tall = (1 + int(_pick("ground_top.tall", v, x) * 2)) * s
        idx[lip - tall:lip, x % w] = 8
        if tall > s:
            other = (x + (1 if _pick("ground_top.lean", v, x) < 0.5 else -1)) % w
            idx[lip - tall + s:lip, other] = 8
    idx = _despeckle(idx, wrap=True, valid=idx >= 0)
    return _render(idx, cols)


def _wall_idx(w: int, h: int, variant: int) -> np.ndarray:
    """Background ashlar: large blocks, tones 0-2 only (dark and low contrast)."""
    s = _scale(w, h)
    bw, bh = 16 * s, 8 * s
    idx = np.zeros((h, w), int)
    for r in range(-(-h // bh)):
        off = (bw // 2) * (r % 2)
        for c in range(-1, w // bw + 2):
            x0 = c * bw + off
            base = 1
            key = (x0 % w, r)
            lit = bw // 3 + int(_pick("wall.lit", *key) * (bw - 2 - bw // 3))  # highlight fades along the block
            for y in range(r * bh, min(h, r * bh + bh - 1)):
                for x in range(x0, x0 + bw - 1):
                    t = base
                    if y == r * bh and x < x0 + lit:
                        t = 2
                    idx[y, x % w] = t
            cx = x0 + 3 + int(_pick("wall.cx", variant, *key) * (bw - 7))
            cy = r * bh + 2 + int(_pick("wall.cy", variant, *key) * max(1, bh - 5))
            inner = _BAND <= cx % w <= w - 4 - _BAND and _BAND <= cy <= h - 3 - _BAND
            if _pick("wall.crack", variant if inner else 0, *key) < (0.5 if inner else 0.15):  # hairline crack
                if not inner:
                    cx = x0 + 3 + int(_pick("wall.cx", 0, *key) * (bw - 7))
                    cy = r * bh + 2 + int(_pick("wall.cy", 0, *key) * max(1, bh - 5))
                idx[cy % h, cx % w] = 0
                idx[(cy + 1) % h, (cx + 1) % w] = 0
                idx[(cy + 1) % h, (cx + 2) % w] = 0
    return _despeckle(idx)


def make_wall_back(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Side-view background wall: dark, low-contrast stone blocks that sit behind the play layer."""
    w, h = size
    return _render(_wall_idx(w, h, variant), _Pal(palette_path).ramp("stone", 5))


def make_pillar(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Side-view stone column segment (seamless top/bottom), lit from the left."""
    w, h = size
    s = _scale(w, h)
    cw = 10 * s
    x0 = (w - cw) // 2
    idx = np.full((h, w), -1, int)
    prof = [1, 4, 3, 3, 2, 2, 2, 1, 1, 0] if s == 1 else \
        [1, 3, 4, 4, 3, 3, 3, 3, 2, 3, 2, 2, 2, 2, 2, 1, 2, 1, 1, 0]
    for i in range(cw):
        idx[:, x0 + i] = prof[min(len(prof) - 1, i * len(prof) // cw)]
    if s > 1:  # 32 px: tooling marks on the shaft, so no two rows are the same line
        for y in range(h):
            for k in range(1 + int(_pick("pillar.mark", variant, y) * 2)):
                x = x0 + 3 + int(_pick("pillar.mx", variant, y, k) * (cw - 6))
                if idx[y, x] >= 2 and (y % 4) != 3:
                    idx[y, x] = idx[y, x] - 1
    for jy in (7 * s, 15 * s):
        if jy < h:
            idx[jy, x0 + 1:x0 + cw - 1] = 0
            if jy + 1 < h:
                idx[(jy + 1) % h, x0 + 1:x0 + cw - 2] = np.minimum(idx[(jy + 1) % h, x0 + 1:x0 + cw - 2] + 1, 4)
    if variant % 2:
        cy = 3 * s
        idx[cy, x0 + 5 * s] = 0
        idx[cy + 1, x0 + 5 * s] = 0
        idx[cy + 1, x0 + 6 * s] = 0
    idx = _despeckle(idx, wrap=True, valid=idx >= 0)
    return _render(idx, _Pal(palette_path).ramp("stone", 5))


def make_window_arch(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Background wall with an arched window: lit stone frame, sill, night glass with a mullion."""
    w, h = size
    s = _scale(w, h)
    pal = _Pal(palette_path)
    stone = list(pal.ramp("stone", 5))
    sky = list(pal.ramp("sky", 3))
    cols = stone + [sky[0], sky[1]]  # 5 = glass, 6 = glass glint
    idx = _wall_idx(w, h, variant).copy()
    ys, xs = np.mgrid[0:h, 0:w]
    cx = (w - 1) / 2.0
    r_out, top = 5.0 * s, 2 * s
    cy = top + r_out
    bot = h - 3 * s
    inside_out = ((np.abs(xs - cx) <= r_out) & (ys >= cy) & (ys <= bot)) | (((xs - cx) ** 2 + (ys - cy) ** 2 <= r_out ** 2) & (ys < cy))
    r_in = r_out - s
    inside_in = ((np.abs(xs - cx) <= r_in) & (ys >= cy) & (ys < bot)) | (((xs - cx) ** 2 + (ys - cy) ** 2 <= r_in ** 2) & (ys < cy))
    frame = inside_out & ~inside_in
    idx[frame] = 3
    idx[frame & (xs > cx) & (ys > cy)] = 2
    idx[inside_in] = 5
    idx[inside_in & (np.abs(xs - cx) < 0.6 * s + 0.01)] = 3
    glint = inside_in & (xs < cx - 1) & (ys < cy) & (xs - (cx - r_in) + (ys - (cy - r_in)) < 3 * s)
    idx[glint & (idx == 5)] = 6
    idx[bot:bot + s, int(cx - r_out) - s:int(cx + r_out) + 2 * s] = 4
    idx[bot + s:bot + 2 * s, int(cx - r_out):int(cx + r_out) + s] = 1
    idx = _despeckle(idx)
    return _render(idx, cols)


def make_door(palette_path=None, size: tuple[int, int] = (16, 32), variant: int = 0) -> Image.Image:
    """Side-view arched wooden door in a stone frame (16x32: two tiles tall), on background wall."""
    w, h = size
    s = _scale(w, h // 2)
    pal = _Pal(palette_path)
    stone = list(pal.ramp("stone", 5))
    wood = list(pal.ramp("wood", 4))
    iron = list(pal.ramp("metal", 3))
    gold = list(pal.ramp("gold", 3))
    cols = stone + wood + iron + gold  # 0-4 stone, 5-8 wood, 9-11 iron, 12-14 gold
    half = _wall_idx(w, min(h, w), variant)
    idx = np.vstack([half] * (-(-h // half.shape[0])))[:h].copy()
    ys, xs = np.mgrid[0:h, 0:w]
    cx = (w - 1) / 2.0
    r_out = w / 2.0 - s
    cy = 4 * s + r_out
    outer = ((np.abs(xs - cx) <= r_out) & (ys >= cy)) | (((xs - cx) ** 2 + (ys - cy) ** 2 <= r_out ** 2) & (ys < cy))
    r_in = r_out - s
    inner = ((np.abs(xs - cx) <= r_in) & (ys >= cy)) | (((xs - cx) ** 2 + (ys - cy) ** 2 <= r_in ** 2) & (ys < cy))
    idx[outer & ~inner] = 3
    idx[outer & ~inner & (xs > cx)] = 2
    plank = ((xs - int(cx - r_in)) // (3 * s)) % 2
    idx[inner] = np.where(plank[inner] == 0, 6, 7)
    seams = inner & (((xs - int(cx - r_in)) % (3 * s)) == 0) & (xs > cx - r_in + 0.5)
    idx[seams] = 5
    for by in (int(cy) + 2 * s, h - 7 * s):
        band = inner & (ys >= by) & (ys < by + s)
        idx[band] = 10
        idx[inner & (ys == by + s)] = 9
    hx, hy = int(cx + r_in) - 2 * s, int(cy) + 8 * s
    idx[hy:hy + s, hx:hx + 2 * s] = 14
    idx[hy + s:hy + 2 * s, hx:hx + 2 * s] = 13
    idx[h - s:h, :] = 4
    idx[h - s:h, :][:, ::8] = 3
    idx = _despeckle(idx, wrap=False)
    return _render(idx, cols)


# --------------------------------------------------------------------------- props
#
# Props are hand-drawn index maps: one character per pixel, '.' transparent, every other character a
# tone of a named material ramp (light from the top-left). The 1px #000000 outer outline is added after.

_LEGEND = {
    # metal (steel/iron): 4 tones
    "a": ("metal", 4, 0), "b": ("metal", 4, 1), "c": ("metal", 4, 2), "d": ("metal", 4, 3),
    # gold / brass: 4 tones
    "q": ("gold", 4, 0), "g": ("gold", 4, 1), "G": ("gold", 4, 2), "Q": ("gold", 4, 3),
    # wood: 4 tones
    "u": ("wood", 4, 0), "w": ("wood", 4, 1), "W": ("wood", 4, 2), "U": ("wood", 4, 3),
    # leather: 3 tones
    "h": ("leather", 3, 0), "H": ("leather", 3, 1), "j": ("leather", 3, 2),
    # flame: 4 tones
    "f": ("flame", 4, 0), "F": ("flame", 4, 1), "y": ("flame", 4, 2), "Y": ("flame", 4, 3),
    # blood / red liquid: 4 tones
    "r": ("blood", 4, 0), "R": ("blood", 4, 1), "e": ("blood", 4, 2), "E": ("blood", 4, 3),
    # glass: 3 tones
    "i": ("glass", 3, 0), "I": ("glass", 3, 1), "k": ("glass", 3, 2),
    # water / blue liquid / gem: 4 tones
    "n": ("water", 4, 0), "N": ("water", 4, 1), "o": ("water", 4, 2), "O": ("water", 4, 3),
    # magic (crystal): 4 tones
    "p": ("magic", 4, 0), "P": ("magic", 4, 1), "x": ("magic", 4, 2), "X": ("magic", 4, 3),
    # energy: 3 tones
    "v": ("energy", 3, 0), "V": ("energy", 3, 1), "z": ("energy", 3, 2),
    # stone: 4 tones
    "1": ("stone", 4, 0), "2": ("stone", 4, 1), "3": ("stone", 4, 2), "4": ("stone", 4, 3),
    # foliage: 4 tones
    "5": ("foliage", 4, 0), "6": ("foliage", 4, 1), "7": ("foliage", 4, 2), "8": ("foliage", 4, 3),
    # earth / clay floor: 4 tones
    "s": ("earth", 4, 0), "S": ("earth", 4, 1), "t": ("earth", 4, 2), "T": ("earth", 4, 3),
    # tech casing: 3 tones
    "l": ("tech", 3, 0), "L": ("tech", 3, 1), "m": ("tech", 3, 2),
}


def _pixmap(rows: list[str], pal: _Pal, outline: bool = True, legend: dict | None = None) -> Image.Image:
    """Render an index map (`legend` adds or overrides characters, e.g. a lamp ramp picked per palette)."""
    h, w = len(rows), max(len(r) for r in rows)
    leg = {**_LEGEND, **legend} if legend else _LEGEND
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    px = im.load()
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch == "." or ch == " ":
                continue
            mat, n, i = leg[ch]
            px[x, y] = pal.ramp(mat, n)[i]
    return add_outer_outline(im) if outline else im


_SWORD = [
    "..........................",
    "........GG................",
    ".......GGg................",
    "..QQ...Ggq.ddddddddddddd..",
    ".QGGHHHGgqcccccccccccccdd.",
    "..qq...ggq.bbbbbbbbbbbbb..",
    ".......gq.................",
    "........q.................",
    "..........................",
]

_KNIFE = [
    "................",
    "......GG........",
    "..UU..Gddddd....",
    ".UWWwwGcccccddd.",
    "..ww..ggbbbbb...",
    "......g.........",
    "................",
    "................",
]

_POTION = [
    "............",
    ".....UU.....",
    ".....ww.....",
    "....kkii....",
    ".....kI.....",
    "....kIIi....",
    "...kkIIii...",
    "..kkEeeRii..",
    "..kEEeeRRi..",
    "..IeeeRRri..",
    "..IeeRRrri..",
    "...iRRrri...",
    "....iiii....",
    "............",
    "............",
]

_FLASK = [
    "............",
    ".....GG.....",
    ".....gg.....",
    ".....kI.....",
    ".....kI.....",
    "....kkIi....",
    "...kkIIii...",
    "...kOooNi...",
    "..kOOooNNi..",
    "..kOoooNNi..",
    "..koooNNni..",
    "..iNNNnnni..",
    "...iiiiii...",
    "............",
]

_GEM = [
    ".............",
    "....OOOOo....",
    "...OOoooNn...",
    "..OoooooNNn..",
    ".OooooNNNNnn.",
    ".NNNNNNnnnnn.",
    "..NNNNnnnnn..",
    "...NNnnnnn...",
    "....Nnnnn....",
    ".....nnn.....",
    "......n......",
    ".............",
]

_SHARD = [
    "............",
    "......X.....",
    ".....XxP....",
    "....XxxP....",
    "...XxxPPp...",
    "...XxxPPp...",
    "..XxxPPPpp..",
    "...xPPPpp...",
    "....PPpp....",
    ".....Pp.....",
    "............",
    "............",
]

_HEART = [
    "............",
    "............",
    "............",
    "..EE...eR...",
    ".EEee.eeRR..",
    ".EeeeeeeRr..",
    ".eeeeeeRRr..",
    ".eeeeeRRrr..",
    "..eeRRRrr...",
    "...RRRrr....",
    "....Rrr.....",
    ".....r......",
    "............",
    "............",
]

_COIN = [
    "............",
    "....GGGG....",
    "..GGQQGGgg..",
    ".GQQGGGGggq.",
    ".GQGGggGggq.",
    ".GQGgGGqGgq.",
    ".GGGgGGqGgq.",
    ".GGGgqqqggq.",
    ".GgGGGGggqq.",
    "..ggggggqq..",
    "....qqqq....",
    "............",
]

_ENERGY_CELL = [
    "............",
    ".....mm.....",
    ".....mL.....",
    "...mmmmLL...",
    "...mLLLLl...",
    "...mzVVvl...",
    "...mzVVvl...",
    "...mLLLLl...",
    "...mzVVvl...",
    "...mzVvvl...",
    "...mLLLLl...",
    "...mzVVvl...",
    "...mzvvvl...",
    "...mLLLll...",
    "....llll....",
    "............",
]

_CHEST = [
    "..................",
    "...UUWWWWWWWWWW...",
    "..UWWWWWWWWWWWWw..",
    ".GgWWWWWWWWWWWGgw.",
    ".GgWWWWWGGgWWWGgw.",
    ".GgwwwwwGGgwwwGgu.",
    ".GGGGGGGGgqGGGGGu.",
    ".GgWWWWWGgqWWWGgu.",
    ".GgWWWWWWqWWWWGgu.",
    ".GgwwwwwwwwwwwGgu.",
    ".GgWWWWWWWWWWWGgu.",
    ".GgwwwwwwwwwwwGgu.",
    ".qquuuuuuuuuuuqqu.",
    "..uuuuuuuuuuuuuu..",
    "..................",
]



def make_sword(palette_path=None) -> Image.Image:
    """Straight sword pointing right: gold pommel and guard, leather grip, three-tone steel blade."""
    return _pixmap(_SWORD, _Pal(palette_path))


def make_knife(palette_path=None) -> Image.Image:
    """Throwing knife: wooden handle, brass guard, short steel blade."""
    return _pixmap(_KNIFE, _Pal(palette_path))


def make_potion(palette_path=None) -> Image.Image:
    """Round glass bottle with a cork, two-thirds full of red tonic with a lit meniscus."""
    return _pixmap(_POTION, _Pal(palette_path))


def make_flask(palette_path=None) -> Image.Image:
    """Conical flask with a brass cap and blue liquid."""
    return _pixmap(_FLASK, _Pal(palette_path))


def make_gem(palette_path=None) -> Image.Image:
    """Brilliant-cut gem: lit table and crown, shaded pavilion."""
    return _pixmap(_GEM, _Pal(palette_path))


def make_shard(palette_path=None) -> Image.Image:
    """Magic crystal shard, lit facet on the left."""
    return _pixmap(_SHARD, _Pal(palette_path))


def make_heart(palette_path=None) -> Image.Image:
    """Heart pickup with a soft top-left highlight."""
    return _pixmap(_HEART, _Pal(palette_path))


def make_coin(palette_path=None) -> Image.Image:
    """Gold coin: lit rim on the top-left, embossed face, shaded lower rim."""
    return _pixmap(_COIN, _Pal(palette_path))


def make_energy_cell(palette_path=None) -> Image.Image:
    """Sci-fi energy cell: tech casing, terminal and three glowing charge windows."""
    return _pixmap(_ENERGY_CELL, _Pal(palette_path))


def make_chest(palette_path=None) -> Image.Image:
    """Closed treasure chest: planked lid and body, gold bands and lock plate."""
    return _pixmap(_CHEST, _Pal(palette_path))


def _blit(canvas: list[list[str]], rows: list[str], x: int, y: int) -> None:
    for dy, row in enumerate(rows):
        for dx, ch in enumerate(row):
            if ch != "." and 0 <= y + dy < len(canvas) and 0 <= x + dx < len(canvas[0]):
                canvas[y + dy][x + dx] = ch


def _grid(w: int, h: int) -> list[list[str]]:
    return [["."] * w for _ in range(h)]


def _rows(canvas: list[list[str]]) -> list[str]:
    return ["".join(r) for r in canvas]


def _stairs_idx(w: int, h: int, steps: int, s: int, facing: str = "right", grate: bool = False) -> np.ndarray:
    """Tone map (0-4, -1 transparent) of a staircase rising to the right.

    The steps are teeth on a diagonal: each tooth has a lit tread (top edge 4, nosing 3), a lit riser on
    its exposed left end and a mid-tone face; a dark stringer line runs along the diagonal through the inner
    corners and the mass below it is the stair's support in shade (tone 1, sparse joints). `facing="left"`
    mirrors it and re-lights it from the top-left (risers then face away from the light)."""
    idx = np.full((h, w), -1, int)
    sw, rise = w // steps, h // steps
    ys, xs = np.mgrid[0:h, 0:w]
    solid = np.zeros((h, w), bool)
    tops = []
    for i in range(steps):
        x0, x1 = i * sw, (w if i == steps - 1 else (i + 1) * sw)
        top = h - (i + 1) * rise
        solid[top:, x0:x1] = True
        tops.append((x0, x1, top))
    # diagonal through the inner corners: x * rise / sw + y == h  (45 degrees when sw == rise)
    d = xs * rise / sw + ys
    teeth = solid & (d < h)
    line = solid & (d >= h) & (d < h + s)
    mass = solid & (d >= h + s)
    idx[mass] = 1
    idx[line] = 0
    lit = facing == "right"
    for i, (x0, x1, top) in enumerate(tops):
        tooth = teeth & (xs >= x0) & (xs < x1)
        idx[tooth] = 2
        prev_top = h - i * rise
        for x in range(x0, x1):
            col = np.nonzero(tooth[:, x])[0]
            if not len(col):
                continue
            y0 = col[0]
            idx[y0, x] = 4
            for k in range(1, s + 1):
                if y0 + k < h and tooth[y0 + k, x]:
                    idx[y0 + k, x] = 3
            if grate and (x - x0) % 3 == 2 and y0 + s + 1 < h and tooth[y0 + s + 1, x]:
                idx[y0 + s + 1, x] = 1
        # riser: the tooth's exposed left end, between this tread and the one below
        for k in range(s):
            xr = x0 + k
            rows = np.arange(top + 1 + (0 if k == 0 else 1), min(prev_top, h))
            rows = rows[teeth[rows, xr]] if len(rows) else rows
            idx[rows, xr] = (3 if k == 0 else 3) if lit else (1 if k == 0 else 2)
    # sparse joints in the shaded mass (stone texture, no grid)
    pts = np.argwhere(mass & (d >= h + 3 * s))
    for j, (y, x) in enumerate(pts):
        if _pick("stair.joint", w, h, int(x), int(y)) < 0.06 and x + s < w and mass[y, x + s]:
            idx[y, x:x + 2 * s] = 0 if idx[y, x] == 1 else idx[y, x]
    if facing == "left":
        idx = idx[:, ::-1].copy()
    return idx


def make_stair_step(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0,
                    facing: str = "right", material: str = "stone") -> Image.Image:
    """One staircase unit: two treads, a full-height step on the right and a half-height step on the left.

    Placed on a diagonal (each next unit one tile right and one tile up) the units form a continuous
    staircase with even half-tile steps; fill under it with `ground_fill` or `wall_back`. The treads are
    lit teeth over a dark stringer line; the support under the stringer is in shade. `facing="left"` draws
    the unit for a staircase rising to the left (mirrored, still lit from the top-left: its risers face
    right and fall into shade).
    """
    if facing not in ("right", "left"):
        raise InputError(f"facing must be 'right' or 'left', got {facing!r}", param="facing")
    w, h = size
    s = _scale(w, h)
    idx = _stairs_idx(w, h, 2, s, facing)
    return _render(idx, _Pal(palette_path).ramp(material, 5))


def make_stair_step_left(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """`stair_step` for a staircase rising to the left."""
    return make_stair_step(palette_path, size, variant, facing="left")


_LEGEND.update({
    # bone / wax: 3 tones
    "B": ("bone", 3, 0), "C": ("bone", 3, 1), "D": ("bone", 3, 2),
})

# Wall fixtures: a riveted iron back plate that is clearly wider than what it holds and flat on the wall,
# the shaft or candle in front of it held by a ring; flames in two frames. Small = 8x16 (16 px tiles),
# big = 16x32 (32 px tiles), each drawn natively.
_TORCH_FLAME_BIG = (
    [".......f......",
     "......ff......",
     "......fFf.....",
     ".....fFFf.....",
     ".....FFyFf....",
     "....FFyyyF....",
     "....FyyYyF....",
     "...FFyYYYyF...",
     "...FyyYYYyF...",
     "....FyyYyyF..."],
    ["......f.......",
     "......ff......",
     ".....fFf......",
     ".....fFFf.....",
     "....fFyFF.....",
     "....FyyyFF....",
     "....FyYyyF....",
     "...FyYYYyFF...",
     "...FyYYYyyF...",
     "....FyyYyyF..."],
)
_TORCH_BIG = [
    "................",
    "................",
    "................",
    "................",
    "................",
    "................",
    "................",
    "................",
    "................",
    "................",
    "................",
    "....cccccccb....",
    ".....ddccbb.....",
    "......cbbbb.....",
    "..ccccWwwuccca..",
    "..cddbWwwubcca..",
    "..cbbbWwwubbaa..",
    "..cbccddccbbaa..",
    "..cbbbaaaabbaa..",
    "..cbbbWwwubbaa..",
    "..cbbbWwwubbaa..",
    "..cbbbWwwubbaa..",
    "..cbbbWwwubbaa..",
    "..cbccddccbbaa..",
    "..cbbbaaaabbaa..",
    "..cbbbWwwubbaa..",
    "..cddbWwwubcca..",
    "..cbbbWwwubbaa..",
    "..baaaWwwuaaaa..",
    "......wwuu......",
    ".......wu.......",
    "................",
]
# Flames burn from a hot core at the fuel (Y, white-hot, and y around it: 4+ px each, so the lighting maps'
# `auto` and `flame` presets find them, maps.MIN_EMISSIVE_AREA) through orange tongues (F) to dark-red tips (f)
# at the top: the light sits low in the flame, never on its top-left like a lit surface.
_TORCH_FLAME_SMALL = (
    ["....f...",
     "...fF...",
     "...FyF..",
     "..FyyF..",
     "..FyYy..",
     "..FYYy.."],
    ["...f....",
     "...Ff...",
     "..FyF...",
     "..FyyF..",
     "..yYyF..",
     "..yYYF.."],
)
# Every drawing keeps a 1 px margin for its contour (P8): the shaft stub ends a row above the canvas bottom.
# What touches a flame (the cup rim; the candle's charred top round the wick) is never the palette's near-white:
# the `flame` preset grows the white-hot core into near-white neighbours, and the cup is not on fire.
_TORCH_SMALL = [
    "........",
    "........",
    "........",
    "........",
    "........",
    "........",
    "........",
    "..ccca..",
    ".cbddaa.",
    ".cbWuaa.",
    ".cbWuaa.",
    ".cbddaa.",
    ".cbWuaa.",
    ".bbWuaa.",
    "...Wu...",
    "........",
]


def _fixture(body: list[str], flame: list[str], fx: int, fy: int, pal: _Pal) -> Image.Image:
    c = [list(r) for r in body]
    _blit(c, flame, fx, fy)
    return _pixmap(_rows(c), pal)


def make_torch(palette_path=None, frame: int = 0, size: tuple[int, int] | None = None) -> Image.Image:
    """Wall torch: a riveted iron back plate on the wall, the wooden shaft in front of it held by two iron
    rings, an iron cup and a two-frame flame. 8x16 (drawn again at 16x32 for 32 px tiles)."""
    pal = _Pal(palette_path)
    if size is not None and size[0] >= 16 and size[1] >= 32:
        return _fixture(_TORCH_BIG, _TORCH_FLAME_BIG[frame % 2], 1, 1, pal)
    return _fixture(_TORCH_SMALL, _TORCH_FLAME_SMALL[frame % 2], 0, 1, pal)


# Candle flames: a white-hot core (Y) low in the flame wrapped in yellow (y, 5+ px), orange (F) and, on the
# big drawing, a dark-red rim (f) glowing on the plate.
_CANDLE_FLAME_BIG = (
    ["...f...",
     "..fFf..",
     ".fFyFf.",
     "fFyyyFf",
     "fFyYyFf",
     ".FyYyF.",
     "..yYy.."],
    ["..f....",
     ".fFf...",
     ".fFyFf.",
     "fFyyyFf",
     "fFyYyFf",
     ".FyYyF.",
     "..yYy.."],
)
_SCONCE_BIG = [
    "................",
    "................",
    "................",
    "....cbbbbba.....",
    "...cbbbbbbba....",
    "...cbbbbbbba....",
    "...cbbbbbbba....",
    "...cbbbbbbba....",
    "...cbbBBBbba....",
    "...cbbDCBbba....",
    "...cbbDCBbba....",
    "...cbbDCBbba....",
    "...cbbDCBbba....",
    "...cbbDCBbba....",
    "...cbbDCBbba....",
    "..dddddddddcc...",
    "...baaaaaaaa....",
    "...cbbbdcbbba...",
    "...cbbbdcbbba...",
    "...cbbbdcbbba...",
    "....cbbdcbba....",
    ".....cbdcba.....",
    "......dcba......",
    ".......ba.......",
    "................",
    "................",
    "................",
    "................",
    "................",
    "................",
    "................",
    "................",
]
# 8x16: the candle on its drip pan in front of the plate, the flame over the plate's top, all 1 px inside the
# canvas so the contour closes round it (P8).
_SCONCE_SMALL = (
    ["........",
     "...F....",
     "...Fy...",
     "..FyyF..",
     "..FyYF..",
     ".cyYYFb.",
     ".cbBBba.",
     ".cbDCba.",
     ".cbDCba.",
     ".cbDCba.",
     ".ddddcc.",
     ".bbaaaa.",
     "..bdca..",
     "...dc...",
     "........",
     "........"],
    ["........",
     "....F...",
     "...yF...",
     "..FyyF..",
     "..FYyF..",
     ".cFYYyb.",
     ".cbBBba.",
     ".cbDCba.",
     ".cbDCba.",
     ".cbDCba.",
     ".ddddcc.",
     ".bbaaaa.",
     "..bdca..",
     "...dc...",
     "........",
     "........"],
)


def make_sconce(palette_path=None, frame: int = 0, size: tuple[int, int] | None = None) -> Image.Image:
    """Wall sconce: an iron back plate on the wall, a wax candle in front of it on a drip pan held by a
    stem, a two-frame candle flame over the plate's top. 8x16 (drawn again at 16x32 for 32 px tiles)."""
    pal = _Pal(palette_path)
    if size is not None and size[0] >= 16 and size[1] >= 32:
        return _fixture(_SCONCE_BIG, _CANDLE_FLAME_BIG[frame % 2], 4, 1, pal)
    return _pixmap(_SCONCE_SMALL[frame % 2], pal)


# The lamp is a glass tube between two metal caps: the glass forms the silhouette's sides (the light stands
# at the silhouette, so the lighting maps' `auto` preset reads it as a light, not a lit inlay) and its tones
# run from a glow rim (J) through bright (K) to a hot core (M) that the second frame dims. One contour (P8):
# the caps shade to the mid tech tone at the edge; the darkest (l) only under the top cap, inside.
_WALL_LIGHT_BIG = [
    "................",
    "................",
    "................",
    "....mmmmmmmL....",
    "...mmLLLLLLLL...",
    "...mLllllllLL...",
    ".....JKKKKJ.....",
    ".....JKKKKJ.....",
    ".....JKMMKJ.....",
    ".....JKMMKJ.....",
    ".....JKMMKJ.....",
    ".....JKMMKJ.....",
    ".....JKMMKJ.....",
    ".....JKKKKJ.....",
    ".....JKKKKJ.....",
    "...mmLLLLLLLL...",
    "...LLLLLLLLLL...",
    "....LLLLLLLL....",
    "................",
    "................",
]
_WALL_LIGHT_SMALL = [
    "........",
    ".mmmmmL.",
    ".mllllL.",
    "..JKKJ..",
    "..JKMJ..",
    "..JKMJ..",
    "..JKKJ..",
    "..JKKJ..",
    ".mmLLLL.",
    "..LLLL..",
    "........",
]
# Lamp ramps in order of preference: the kit's energy cyan where the palette has a cyan bright and saturated
# enough to read as a light (maps' emission presets), else its amber gold (rim on the gold's second or first
# tone: a light needs a darker glow round its bright core), else the flame ramp.
_LAMPS = (("energy", 1), ("gold", 1), ("gold", 0), ("flame", 1))


def _lamp_legend(material: str, rim: int) -> dict:
    return {"J": (material, 4, rim), "K": (material, 4, 2), "M": (material, 4, 3)}


def make_wall_light(palette_path=None, frame: int = 0, size: tuple[int, int] | None = None) -> Image.Image:
    """Sci-fi wall light (replaces the torch): a glowing glass tube between two metal caps; the second
    frame dims its white-hot core (a slow flicker). The glass is the palette's energy cyan, or its amber
    gold when the palette has no cyan that glows (the light must glow: :func:`mode8.maps.emission_mask_image`
    finds it with ``emissive="auto"``). 8x11 (drawn again at 16x20 for 32 px tiles)."""
    from .maps import emission_mask_image

    pal = _Pal(palette_path)
    rows = _WALL_LIGHT_BIG if size is not None and size[0] >= 16 else _WALL_LIGHT_SMALL
    lamp = _LAMPS[0]  # a palette with no light colors at all (1-bit, pastel) keeps the kit's cyan
    dark = prop_outline_color(palette_path)  # judged with the default D5 contour (a black one only helps)
    for cand in _LAMPS:
        probe = _recolor_black(_pixmap(rows, pal, legend=_lamp_legend(*cand)), dark)
        if np.asarray(emission_mask_image(probe, emissive="auto"))[..., 3].any():
            lamp = cand
            break
    if frame % 2:
        rows = [r.replace("M", "K") for r in rows]
    return _pixmap(rows, pal, legend=_lamp_legend(*lamp))


def _ledge_slab(w: int, s: int, joints: list[int], idx: np.ndarray) -> int:
    """Draw a one-way stone slab across the top of `idx` (lit top edge, nosing, face with joints, a 1 px
    shaded lower edge); returns its thickness."""
    t = 6 * s
    idx[0:s, :] = 4
    idx[s:2 * s, :] = 3
    idx[2 * s:t - 1, :] = 2
    idx[t - 1, :] = 1
    if s > 1:
        idx[t - 2, :] = 2
    for jx in joints:
        idx[s:t - 1, jx % w] = 1
        idx[s:t - 2, (jx + 1) % w] = 3
    if s > 1:  # 32 px: weathering pits on the face (rows would otherwise repeat like an upscale)
        for y in range(2 * s, t - 2):
            x = int(_pick("ledge.pit", w, y) * (w - 2)) + 1
            if idx[y, x] == 2 and idx[y, x + 1] == 2:
                idx[y, x:x + 2] = 1 if y % 2 else 3
    return t


def _corbel(idx: np.ndarray, cx: float, top: int, s: int) -> None:
    """A solid stepped stone bracket under a slab (it carries the slab from the wall): 8s wide under the
    slab, narrowing by s on each side every 2s rows; lit left faces, shaded right faces and step soffits."""
    h, w = idx.shape
    half, y = 4 * s, top
    x_lo = int(round(cx - half))
    while half >= s and y + 2 * s <= h:
        x0, x1 = int(round(cx - half)), int(round(cx + half))
        idx[y:y + 2 * s, x0:x1] = 2
        idx[y:y + 2 * s, x0:x0 + 1] = 3
        idx[y:y + 2 * s, x1 - 1:x1] = 1
        y += 2 * s
        half -= s
        if half >= s and y < h:  # soffit of the step just above: shade where the next step is narrower
            nx0, nx1 = int(round(cx - half)), int(round(cx + half))
            idx[y - 1, x0:nx0] = 1
            idx[y - 1, nx1:x1] = 1
    if y < h:
        idx[y - 1, int(round(cx - s)):int(round(cx + s))] = 1
    del x_lo


def make_ledge(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """One-way stone ledge (seamless left/right): lit top edge and nosing, slab face with joints, shaded
    lower edge; transparent below. Every third variant carries a corbel bracket under its middle."""
    w, h = size
    s = _scale(w, h)
    idx = np.full((h, w), -1, int)
    t = _ledge_slab(w, s, [7 * s + (variant % 2) * 4 * s], idx)
    if variant % 3 == 1:
        _corbel(idx, w / 2.0, t, s)
    idx = _despeckle(idx, wrap=True, valid=idx >= 0)
    return _render(idx, _Pal(palette_path).ramp("stone", 5))


def _ledge_end(palette_path, size, variant, side: str) -> Image.Image:
    w, h = size
    s = _scale(w, h)
    idx = np.full((h, w), -1, int)
    t = _ledge_slab(w, s, [10 * s], idx)
    # the free end: bevelled corners and an end face, lit on the left cap, in shade on the right cap
    idx[s:t - 1, 0:s] = 3 if side == "left" else 1
    idx[0:s, 0:2 * s] = 4
    idx[0:s, 0:s] = -1
    idx[t - s:t, 0:s] = -1
    if side == "right":
        idx = idx[:, ::-1].copy()
        idx[0:s, w - 2 * s:w - s] = 3
    _corbel(idx, 6.0 * s if side == "left" else w - 6.0 * s, t, s)
    idx = _despeckle(idx, wrap=False, valid=idx >= 0)
    return _render(idx, _Pal(palette_path).ramp("stone", 5))


def make_ledge_left(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Left end of a ledge: the slab's rounded end over a corbel bracket that carries it from the wall."""
    return _ledge_end(palette_path, size, variant, "left")


def make_ledge_right(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Right end of a ledge (the end face in shade), over a corbel bracket."""
    return _ledge_end(palette_path, size, variant, "right")


_CHAIN = {
    1: [".cc.", "c..b", "c..b", "cccb", ".cb.", ".cb.", ".cb.", ".cb."],
    2: ["..dddd..", ".d.cb.b.", "d..cb..b", "d......b", "c......b", "c......b", ".c....b.", "..cccb..",
        "...cb...", "...cb...", "...cb...", "...cb...", "...cb...", "...cb...", "...cb...", "...cb..."],
}


def make_chain(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Vertical iron chain (seamless top/bottom) to hang a ledge or a platform: open links seen face-on
    alternate with links seen edge-on, lit from the left."""
    w, h = size
    s = 1 if _scale(w, h) == 1 else 2
    pat = _CHAIN[s]
    pw = len(pat[0])
    c = _grid(w, h)
    x0 = (w - (4 if s == 1 else 8)) // 2
    for y in range(h):
        row = pat[y % len(pat)]
        for dx, ch in enumerate(row):
            if ch != "." and x0 + dx < w:
                c[y][x0 + dx] = ch
    del pw
    return _pixmap(_rows(c), _Pal(palette_path), outline=False)


def make_platform(palette_path=None) -> Image.Image:
    """Floating stone platform (side view): bevelled ends, lit top edge and nosing, a joint in the face,
    a carved underside that narrows to a keystone."""
    rows = [
        "................",
        "..444444444444..",
        ".43333333333332.",
        ".32222222122221.",
        ".32222222122221.",
        "..111111111111..",
        "...2222222221...",
        "....11111111....",
        "......1111......",
        "................",
    ]
    return _pixmap(rows, _Pal(palette_path))


def make_stair(palette_path=None, up_right: bool = True) -> Image.Image:
    """Staircase prop (16x16): three lit treads on a diagonal stringer over a shaded support, rising
    right (or, relit, rising left)."""
    idx = np.full((16, 16), -1, int)
    steps = _stairs_idx(14, 14, 3, 1, "right" if up_right else "left")
    # a 4 px tooth leaves one face pixel between its nosing and the stringer: it joins the nosing (P2)
    face = steps == 2
    lonely = face & ~(_neighbors8(np.where(face, 1, 0), wrap=False) == 1).any(0)
    steps[lonely] = 3
    idx[1:15, 1:15] = steps
    cols = list(_Pal(palette_path).ramp("stone", 5))
    if cols[3] == cols[4] and cols[2] != cols[3]:
        cols[3] = cols[2]  # a stone ramp with a single light: the nosing takes the mid tone so the tread reads (P5)
    im = _render(idx, cols)
    return add_outer_outline(im)



def make_gate(palette_path=None) -> Image.Image:
    """Iron portcullis tile (seamless): bevelled bars and a riveted cross band; gaps stay transparent."""
    bar = "dcb"
    rows = []
    for y in range(16):
        if y in (6, 7, 8):
            rows.append(("dddddddddddddddd", "cccccccccccccccc", "aaaaaaaaaaaaaaaa")[y - 6])
            continue
        r = ["."] * 16
        for bx in (2, 7, 12):
            for i, ch in enumerate(bar):
                r[bx + i] = ch
        if y in (5, 9):
            for bx in (2, 7, 12):
                r[bx + 1] = "b" if y == 5 else "a"
        rows.append("".join(r))
    for bx in (3, 8, 13):  # brass rivets on the band, 2 px each
        rows[6] = rows[6][:bx] + "g" + rows[6][bx + 1:]
        rows[7] = rows[7][:bx] + "g" + rows[7][bx + 1:]
    return _pixmap(rows, _Pal(palette_path), outline=False)


def make_crate(palette_path=None) -> Image.Image:
    """Opaque 16x16 wooden crate tile: bevelled frame, planks, diagonal brace, iron corner nails."""
    rows = [
        "UUUUUUUUUUUUUUUw",
        "UWWWWWWWWWWWWWwu",
        "UWuuuuuuuuuuuWwu",
        "UWuWWWWWWWWUuWwu",
        "UWuWWWWWWWUWuWwu",
        "UWuwwwwwwUWwuWwu",
        "UWuWWWWWUWWwuWwu",
        "UWuWWWWUWWWWuWwu",
        "UWuwwwUWwwwwuWwu",
        "UWuWWUWWWWWWuWwu",
        "UWuWUWWWWWWWuWwu",
        "UWuUWwwwwwwwuWwu",
        "UWuuuuuuuuuuuWwu",
        "UWWWWWWWWWWWWWwu",
        "Uwwwwwwwwwwwwwwu",
        "wuuuuuuuuuuuuuuu",
    ]
    return _pixmap(rows, _Pal(palette_path), outline=False)


def make_signpost(palette_path=None) -> Image.Image:
    """Wooden signpost on a stone footing with two arrow boards (right and left)."""
    c = _grid(24, 44)
    for y in range(5, 39):
        c[y][10] = "W"
        c[y][11] = "W"
        c[y][12] = "w"
        c[y][13] = "u"
    c[4][10:14] = list("UUWw")
    _blit(c, [
        "UUUUUUUUUUU..",
        "UWWWWWWWWWWU.",
        "UWuuuWuuWWWwU",
        "UWWWWWWWWWWw.",
        "wwwwwwwwwww..",
    ], 8, 9)
    _blit(c, [
        "..UUUUUUUUUUU",
        ".UWWWWWWWWWWw",
        "UWWWuuWuuuWWw",
        ".wWWWWWWWWWWw",
        "..wwwwwwwwwww",
    ], 2, 18)
    _blit(c, [
        "..44443..",
        ".3333332.",
        "333333322",
        "222222221",
        ".1111111.",
    ], 7, 38)
    return _pixmap(_rows(c), _Pal(palette_path))


def make_whip(power: bool = False, palette_path=None) -> Image.Image:
    """Braided leather whip in a loose S-curve: a wrapped wooden grip with an iron pommel, a lash that
    thins toward the tip and a light popper; with `power`, an iron chain lash ending in a spiked ball."""
    import math

    w, h = (48, 14) if power else (36, 12)
    c = _grid(w, h)
    mid = h // 2
    # grip: a 2 px iron pommel, wraps shaded in bands (every tone a cluster, P2)
    _blit(c, ["dWWWww", "dWwwuu", ".wuuu."], 1, mid - 1)
    x_end = w - (11 if power else 3)
    for x in range(7, x_end):
        t = (x - 7) / max(1, x_end - 7)
        y = mid + int(round(2.2 * math.sin(t * 2 * math.pi * 0.9)))
        thick = 2 if t < 0.7 or power else 1
        band = ((x - 7) // 2) % 2 == 0  # the braid alternates every 2 px from the grip on
        if power:
            c[y][x] = "d" if band else "c"
            c[y + 1][x] = "b" if band else "a"
        else:
            c[y][x] = "j" if band else "H"
            if thick == 2:
                c[y + 1][x] = "h"
    if power:
        yb = mid + int(round(2.2 * math.sin(2 * math.pi * 0.9))) - 3
        _blit(c, ["...Q...", "..QGg..", ".QGGgq.", "QGGggqq", ".Ggggq.", "..gqq..", "...q..."], w - 10, yb)
    else:
        yt = mid + int(round(2.2 * math.sin(2 * math.pi * 0.9)))
        _blit(c, ["HH", "jj"], x_end, yt)
    return _pixmap(_rows(c), _Pal(palette_path))


def make_iso_tile(palette_path=None) -> Image.Image:
    """32x16 2:1 dimetric floor diamond: lit back rims, shaded front rims, four inset flagstones."""
    w, h = 32, 16
    hh, cx, top = 7, 16, 1
    c = _grid(w, h)
    rows = []
    for k in range(hh):
        rows.append((top + k, cx - 2 * k - 2, cx + 2 * k + 1))
    for k in range(hh):
        rows.append((top + hh + k, cx - 2 * (hh - 1 - k) - 2, cx + 2 * (hh - 1 - k) + 1))
    for i, (y, x0, x1) in enumerate(rows):
        for x in range(x0, x1 + 1):
            # Iso-space coordinates: u runs down-right, v down-left; joints split the floor in 2x2.
            u = (x - cx) / 2.0 + (y - 7.5)
            v = -(x - cx) / 2.0 + (y - 7.5)
            ch = "t"
            if abs(u) < 0.6 or abs(v) < 0.6:
                ch = "S"
            c[y][x] = ch
        if i < hh:
            c[y][x0] = c[y][x0 + 1] = "T"
            c[y][x1] = c[y][x1 - 1] = "T"
        else:
            c[y][x0] = c[y][x0 + 1] = "S"
            c[y][x1] = c[y][x1 - 1] = "s"
    return _pixmap(_rows(c), _Pal(palette_path))


# --------------------------------------------------------------------------- top-down props (T3-4)


def _blobs(w: int, h: int, blobs, tones=(-0.05, 0.25, 0.55, 0.8)) -> tuple[np.ndarray, np.ndarray]:
    """Shade overlapping spheres lit from the top-left (and a little from the front); returns
    (mask, tone 0-4). Where spheres overlap the nearer (higher) surface wins, so leaf masses read as clumps."""
    ys, xs = np.mgrid[0:h, 0:w].astype(float) + 0.5
    best = np.full((h, w), -1.0)
    shade = np.zeros((h, w))
    for (bx, by, r) in blobs:
        d2 = ((xs - bx) ** 2 + (ys - by) ** 2) / (r * r)
        inside = d2 <= 1.0
        z = np.sqrt(np.clip(1 - d2, 0, 1))
        nx, ny = (xs - bx) / r, (ys - by) / r
        lam = -nx * 0.55 - ny * 0.65 + z * 0.52
        upd = inside & (z > best - 0.05)
        shade = np.where(upd, lam, shade)
        best = np.where(upd, np.maximum(best, z), best)
    mask = best >= 0
    return mask, np.digitize(shade, list(tones))


def _trunk(idx: np.ndarray, cx: float, y0: int, y1: int, width: int, base: int = 0, tones=(7, 8, 6, 5)) -> None:
    """A trunk `width` px wide from y0 to y1 (lit left), with a root flare `base` px wider at the bottom."""
    x0 = int(round(cx - width / 2.0))
    for y in range(y0, y1):
        for k in range(width):
            idx[y, x0 + k] = tones[min(len(tones) - 1, k * len(tones) // width)]
    if base:
        idx[y1 - 1, x0 - base:x0 + width + base] = tones[2]
        idx[y1 - 1, x0 - base] = tones[1]
        idx[y1 - 1, x0 + width + base - 1] = tones[3]
        idx[y1 - 2, x0 - 1] = tones[1]
        idx[y1 - 2, x0 + width] = tones[3]


def _tree_idx(w: int, h: int, variant: int) -> tuple[np.ndarray, list[str]]:
    """Tone map of a tree in 3/4 top-down view: 0-4 leaves (foliage), 5-8 wood or 9-11 pale bark.

    Variant 0 a round broadleaf, 1 a conifer of stacked tiers, 2 a birch (pale trunk, airy crown).
    Proportions follow the canvas, so the 16x24 `tree_small` is drawn natively, not shrunk."""
    idx = np.full((h, w), -1, int)
    f = h / 32.0
    cx = w / 2.0
    v = variant % 3
    if v == 0:
        trunk_top, trunk_bot = int(h * 0.55), h - 2
        _trunk(idx, cx, trunk_top, trunk_bot, max(2, int(round(4 * f))), base=1)
        # on the small canvas the crown sits 0.3 px lower: its outline then steps in even runs (P8 jaggies)
        dy = 0.0 if f >= 0.9 else 0.3
        blobs = [(cx, 9.5 * f + dy, 7.6 * f), (cx - 5 * f, 13 * f + dy, 5.0 * f), (cx + 5 * f, 13 * f + dy, 5.0 * f),
                 (cx, 15.5 * f + dy, 6.0 * f), (cx - 3 * f, 6.5 * f + dy, 4.0 * f), (cx + 3 * f, 7 * f + dy, 4.2 * f)]
        m, tone = _blobs(w, h, blobs)
        idx[m] = tone[m]
    elif v == 1:
        _trunk(idx, cx, int(h * 0.72), h - 2, max(2, int(round(3 * f))))
        tiers = 4 if f >= 0.9 else 3
        top, bottom = 1.5, h * 0.82
        for t in range(tiers):
            ty0 = top + (bottom - top) * t / (tiers + 0.6)
            ty1 = top + (bottom - top) * (t + 1.6) / (tiers + 0.6)
            half = (w / 2.0 - 1.5) * (0.45 + 0.55 * (t + 1) / tiers)
            for y in range(int(ty0), min(h, int(ty1))):
                frac = (y + 0.5 - ty0) / max(1.0, ty1 - ty0)
                hw = half * min(1.0, 0.15 + frac)
                for x in range(w):
                    dx = x + 0.5 - cx
                    if abs(dx) <= hw:
                        side = dx / max(hw, 0.5)
                        tone = 3 if side < -0.35 else 2 if side < 0.3 else 1
                        if frac > 0.82:
                            tone = 0 if side > -0.2 else 1
                        elif frac < 0.18 and side < 0.2:
                            tone = 4 if t == 0 else 3
                        idx[y, x] = tone
    else:
        _trunk(idx, cx - 0.5, int(h * 0.45), h - 2, max(2, int(round(3 * f))), tones=(10, 11, 10, 9))
        for (my, mx) in ((0.6, -1), (0.7, 0), (0.82, -1)):
            yy = int(h * my)
            xx = int(round(cx - 0.5 - 1.5 * f)) + 1 + mx
            if 0 <= yy < h and idx[yy, xx] >= 9:
                idx[yy, xx:xx + 2] = 0
        blobs = [(cx - 3.5 * f, 9 * f, 5.0 * f), (cx + 3.5 * f, 7.5 * f, 4.6 * f), (cx + 1 * f, 14.5 * f, 5.2 * f),
                 (cx - 5 * f, 15 * f, 3.6 * f), (cx + 6 * f, 13 * f, 3.4 * f)]
        m, tone = _blobs(w, h, blobs, tones=(0.0, 0.3, 0.6, 0.85))
        idx[m] = np.minimum(tone[m] + 1, 4)
    return _despeckle(idx, wrap=False, valid=idx >= 0), []


def _fold_rare(idx: np.ndarray, min_px: int = 4) -> np.ndarray:
    """Give every tone used on fewer than `min_px` pixels the most common other tone around it (P7)."""
    while True:
        vals, cnt = np.unique(idx[idx >= 0], return_counts=True)
        rare = [int(v) for v, c in zip(vals, cnt) if c < min_px]
        if not rare or len(vals) <= 2:
            return idx
        v = rare[0]
        pad = np.pad(idx, 1, constant_values=-1)
        votes: dict[int, int] = {}
        for y, x in np.argwhere(idx == v):
            for dy, dx in ((0, 1), (1, 0), (2, 1), (1, 2)):
                t = int(pad[y + dy, x + dx])
                if t >= 0 and t != v:
                    votes[t] = votes.get(t, 0) + 1
        if not votes:
            return idx
        idx[idx == v] = max(votes, key=lambda t: (votes[t], -t))


def make_tree(palette_path=None, variant: int = 0, size: tuple[int, int] = (24, 32)) -> Image.Image:
    """Tree in 3/4 top-down view (24x32; `tree_small` 16x24): variant 0 a round broadleaf with clustered
    leaf masses, 1 a conifer of stacked tiers, 2 a birch with a pale marked trunk and an airy crown.
    Lit from the top-left; pair it with :func:`make_shadow` for a contact shadow."""
    w, h = size
    pal = _Pal(palette_path)
    cols = list(pal.full_ramp("foliage", 5)) + list(pal.ramp("wood", 4)) + list(pal.ramp("bone", 3))
    idx, _ = _tree_idx(w, h, variant)
    return add_outer_outline(_render(_fold_rare(idx), cols))


def make_bush(palette_path=None, variant: int = 0) -> Image.Image:
    """Low round bush (16x12) of three leaf clumps; variant 1 carries red berries."""
    w, h = 16, 12
    pal = _Pal(palette_path)
    cols = list(pal.full_ramp("foliage", 5)) + list(pal.ramp("blood", 3))
    # the top clump stays below row 0 so the contour closes over it (P8)
    m, tone = _blobs(w, h, [(5.0, 6.5, 4.2), (10.5, 6.0, 4.4), (8.0, 4.6, 3.6)] if variant % 2 == 0 else
                     [(4.5, 7.0, 3.8), (8.5, 5.0, 4.4), (11.5, 7.0, 3.6)])
    m[h - 1:, :] = False
    idx = np.where(m, tone, -1)
    idx[h - 2][idx[h - 2] >= 0] = np.minimum(idx[h - 2][idx[h - 2] >= 0], 1)
    if variant % 2 == 1:
        for (x, y) in ((5, 5), (9, 7), (11, 4)):
            idx[y, x:x + 2] = 6
            idx[y + 1, x] = 5
    idx = _despeckle(idx, wrap=False, valid=idx >= 0)
    return add_outer_outline(_render(idx, cols))


# 10 px wide on the 12x10 canvas: a 1 px margin all round for the contour (P8); every tone a cluster (P2).
_ROCKS = (
    ["....3333....", "..33444333..", ".3344443332.", ".3444433322.", ".3344333222.",
     ".3333332221.", "..33322211..", "...111111..."],
    ["............", "............", "....3333....", "..33444433..", ".3444443332.",
     ".3333333222.", ".2222221111.", "..11111111.."],
    ["....6677....", "..66777433..", ".3667744332.", ".3444433322.", ".3344333222.",
     ".3333332221.", "..33322211..", "...111111..."],
)


def make_rock(palette_path=None, variant: int = 0) -> Image.Image:
    """Boulder (12x10) lit from the top-left: 0 a round boulder, 1 a flat slab, 2 a mossy boulder."""
    pal = _Pal(palette_path)
    cols = list(pal.full_ramp("stone", 5)) + list(pal.full_ramp("foliage", 4))[1:]
    rows = _ROCKS[variant % 3]
    c = _grid(12, 10)
    _blit(c, rows, 0, 1)
    idx = np.array([[-1 if ch == "." else int(ch) for ch in r] for r in _rows(c)])
    return add_outer_outline(_render(idx, cols))


def make_flower(palette_path=None, variant: int = 0) -> Image.Image:
    """A clump of three flowers on leaves (10x10): 0 white daisies, 1 yellow, 2 red. Two open blossoms (lit
    petals 6, shaded petals 5 round a 2 px heart 7) and a bud; every tone a cluster, no speck (P2)."""
    pal = _Pal(palette_path)
    petal = ("bone", "gold", "blood")[variant % 3]
    pt = pal.full_ramp(petal, 3)  # lit and shaded petals stay two values (P5)
    heart = pal.ramp("flame", 4)[2] if petal == "gold" else pal.ramp("gold", 4)[2]
    cols = list(pal.full_ramp("foliage", 5)) + [pt[1], pt[2], heart]
    rows = [
        "..........",
        "...66.....",
        "..6775....",
        "...55.66..",
        ".66..6775.",
        ".55.2.55..",
        ".3222.221.",
        "..332211..",
        "...1111...",
        "..........",
    ]
    idx = np.array([[-1 if ch == "." else int(ch) for ch in r] for r in rows])
    return add_outer_outline(_render(idx, cols))


# Contact shadows: a separate decal per prop (the prop keeps binary alpha, P9). One dark color at one
# partial alpha, a crisp flat ellipse under the prop's footprint, cast a little to the bottom-right (light
# from the top-left). Drawn on the prop's canvas (same top-left), SHADOW_PAD rows taller.
SHADOW_ALPHA = 104
SHADOW_PAD = 3


def make_shadow(image: Image.Image, kind: str | None = None, palette=None) -> Image.Image:
    """Contact shadow decal for a prop image: place it at the prop's top-left, under the prop.

    Trees get a wide canopy shadow round the trunk foot; other props an ellipse as wide as their lowest
    rows. Color: the palette's outline dark (:func:`prop_outline_color`) at alpha `SHADOW_ALPHA`."""
    a = np.asarray(image.convert("RGBA"))
    op = a[..., 3] >= 128
    h, w = op.shape
    out = np.zeros((h + SHADOW_PAD, w, 4), np.uint8)
    if not op.any():
        return Image.fromarray(out, "RGBA")
    rows = np.nonzero(op.any(1))[0]
    bottom = int(rows[-1])
    if kind in ("tree", "tree_small", "iso_tree"):
        cols_ = np.nonzero(op.any(0))[0]
        rx = 0.42 * (cols_[-1] - cols_[0] + 1)
        foot = np.nonzero(op[bottom])[0]
        cx = (foot[0] + foot[-1]) / 2.0 + 1.0
    else:
        band = op[max(0, bottom - 2):bottom + 1].any(0)
        xs = np.nonzero(band)[0]
        rx = 0.5 * (xs[-1] - xs[0] + 1) + 1.0
        cx = (xs[0] + xs[-1]) / 2.0 + 0.5
    ry = max(1.5, rx * (0.32 if kind and kind.startswith("iso_") else 0.28))
    cy = bottom + 0.5
    ys, xs = np.mgrid[0:h + SHADOW_PAD, 0:w].astype(float) + 0.5
    m = ((xs - cx - 0.5) / rx) ** 2 + ((ys - cy) / ry) ** 2 <= 1.0
    rgb = prop_outline_color(palette)
    out[m, :3] = rgb
    out[m, 3] = SHADOW_ALPHA
    return Image.fromarray(out, "RGBA")


# --------------------------------------------------------------------------- sci-fi kit (T3-6)
#
# Hull, doors, stairs, catwalks, pipes and fixtures drawn from the palette's `tech` ramp (accents from
# `energy` and `gold`): no stone, no wood. Tones in the index maps: 0-4 tech, 5-6 energy, 7-9 hazard gold.


def _tech_cols(pal: "_Pal") -> list[RGBA]:
    g = pal.ramp("energy", 3)
    y = pal.ramp("gold", 3)
    return list(pal.ramp("tech", 5)) + [g[1], g[2], y[0], y[1], y[2]]


def _hull_idx(w: int, h: int, variant: int, kind: str = "scifi_panel") -> np.ndarray:
    """Hull plating: four plates meet at the middle of the tile (the seams run through the tile, never
    along its border, so no frame reads round every tile). A horizontal seam is a groove with the lower
    plate's lit edge under it, a vertical seam a single dark line; rivets sit beside the seams. Calm
    variants are bare plates, light ones add a grille or an inset hatch, feature ones a status light."""
    s, area = _area(w, h)
    idx = np.full((h, w), 2, int)
    cls = variant_class(kind, variant) or "calm"
    y0, x0 = h // 2, w // 2
    idx[y0 - 1, :] = 1
    idx[y0, :] = 0
    idx[y0 + 1, :] = 3
    idx[:y0 - 1, x0] = 0
    idx[y0 + 2:, x0] = 0
    t = f"{kind}.{w}x{h}"
    occ = np.zeros((h, w), bool)
    occ[y0 - 1:y0 + 2, :] = True
    occ[:, x0] = True
    grille = ((["0000", "3333", "0000", "3333"],) if s == 1 else
              (["000000", "333333", "000000", "333333", "000000", "333333"],))
    hatch = ((["1111", "1223", "1233", "3333"],) if s == 1 else
             (["111111", "122223", "122233", "122333", "123333", "333333"],))
    light = ((["5566", "5666", "5566"],) if s == 1 else (["555666", "556666", "566666", "556666"],))
    _place(idx, occ, _macro_sites(t + ".light", variant, w, h, 3.0 * s), light,
           _count(cls, {"feature": (1, 1)}, t + "L", variant, 1.0), 1, t + "L", variant)
    _place(idx, occ, _macro_sites(t + ".grille", variant, w, h, 3.0 * s),
           grille if (variant // 8) % 2 == 0 else hatch,
           _count(cls, {"light": (1, 1), "feature": (0, 1)}, t + "G", variant, 1.0), 1, t + "G", variant)
    # rivets beside the seams, one per plate corner where the plate is still bare
    r = 2 * s
    head = np.array([[4, 4]]) if s == 1 else np.array([[4, 3], [3, 1]])
    for (rx, ry) in ((x0 - r - 2, y0 - r - 1), (x0 + r, y0 - r - 1), (x0 - r - 2, y0 + r + 1), (x0 + r, y0 + r + 1)):
        hh, ww = head.shape
        if not occ[max(0, ry - 1):ry + hh + 1, max(0, rx - 1):rx + ww + 1].any():
            idx[ry:ry + hh, rx:rx + ww] = head
    return _tidy(idx, 2)


def make_scifi_panel(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Seamless hull plating (tech ramp): staggered plates with grooved seams; calm variants bare with
    rivets, light ones a grille, feature ones a status light (energy ramp)."""
    w, h = size
    return _render(_hull_idx(w, h, variant), _tech_cols(_Pal(palette_path)))


def make_hazard_stripe(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Sci-fi floor top (seamless left/right): a lit metal deck edge, a band of diagonal hazard stripes,
    hull plating below. The side-view floor of the sci-fi kit (what `ground_top` is to the castle)."""
    w, h = size
    s = _scale(w, h)
    idx = _hull_idx(w, h, variant, "hazard_stripe")
    idx[0:s, :] = 4
    idx[s:2 * s, :] = 3
    band0, band1 = 2 * s, 6 * s
    for y in range(band0, band1):
        for x in range(w):
            if ((x + y) // (2 * s)) % 2 == 0:
                idx[y, x] = 9 if y == band0 else 8 if (x + y) % (2 * s) < s else 7
            else:
                idx[y, x] = 1
    idx[band1, :] = 0
    return _render(idx, _tech_cols(_Pal(palette_path)))


def make_scifi_stair(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0,
                     facing: str = "right") -> Image.Image:
    """Sci-fi staircase unit (same shape as `stair_step`): perforated metal treads with a hazard-gold
    nosing, a dark stringer and a shaded metal support."""
    w, h = size
    s = _scale(w, h)
    idx = _stairs_idx(w, h, 2, s, facing, grate=True)
    idx[idx == 4] = 8  # nosing: hazard gold
    return _render(idx, _tech_cols(_Pal(palette_path)))


def make_scifi_stair_left(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """`scifi_stair` for a staircase rising to the left."""
    return make_scifi_stair(palette_path, size, variant, facing="left")


def make_catwalk(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """One-way metal catwalk (seamless left/right): a lit deck with bolt holes over an open truss of
    diagonal braces; transparent between the braces and below."""
    w, h = size
    s = _scale(w, h)
    idx = np.full((h, w), -1, int)
    idx[0:s, :] = 4
    idx[s:3 * s, :] = 2
    idx[3 * s, :] = 1
    for x in range(2 * s, w - 1, 4 * s):
        idx[s + s // 2, x:x + 2] = 0
    top, bot = 3 * s + 1, 8 * s
    idx[bot:bot + s, :] = 1
    idx[bot, :] = 2
    period = 8 * s
    for x in range(w):
        for y in range(top, bot):
            u = (x + (y - top)) % period
            v = (x - (y - top)) % period
            if u < s or v < s:
                idx[y, x] = 1
    return _render(idx, _tech_cols(_Pal(palette_path)))


def make_pipe(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Vertical pipe (seamless top/bottom; replaces `pillar` in sci-fi): a cylinder lit from the left with
    a bolted flange every tile; variant 1 has a glowing gauge window."""
    w, h = size
    s = _scale(w, h)
    pw = 8 * s
    x0 = (w - pw) // 2
    idx = np.full((h, w), -1, int)
    prof = [1, 3, 4, 3, 2, 2, 1, 0] if s == 1 else [1, 2, 3, 4, 4, 3, 3, 2, 2, 2, 2, 1, 1, 1, 0, 0]
    for i in range(pw):
        idx[:, x0 + i] = prof[i]
    fy = h - 3 * s
    idx[fy:fy + 2 * s, x0 - s:x0 + pw + s] = 2
    idx[fy, x0 - s:x0 + pw + s] = 3
    idx[fy + 2 * s - 1, x0 - s:x0 + pw + s] = 1
    idx[fy:fy + 2 * s, x0 - s] = 3
    idx[fy:fy + 2 * s, x0 + pw + s - 1] = 0
    for bx in (x0, x0 + pw - s):
        idx[fy + s // 2:fy + s // 2 + s, bx:bx + s] = 4 if bx == x0 else 3
    if variant % 2 == 1:
        gy = h // 4
        idx[gy:gy + 3 * s, x0 + 2 * s:x0 + pw - 2 * s] = 6
        idx[gy:gy + 3 * s, x0 + 2 * s] = 5
        idx[gy - 1, x0 + s:x0 + pw - s] = 0
        idx[gy + 3 * s, x0 + s:x0 + pw - s] = 0
    return _render(idx, _tech_cols(_Pal(palette_path)))


def make_vent(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Hull wall with a vent grille (the sci-fi counterpart of `window_arch`): a bevelled frame, dark
    slats with lit lips, two bolts."""
    w, h = size
    s = _scale(w, h)
    idx = _hull_idx(w, h, 0, "vent")
    x0, x1, y0, y1 = 3 * s, w - 3 * s, 3 * s, h - 3 * s
    idx[y0:y1, x0:x1] = 1
    idx[y0, x0:x1] = 1
    idx[y0:y1, x0] = 1
    idx[y1 - 1, x0:x1] = 3
    idx[y0:y1, x1 - 1] = 3
    for y in range(y0 + s, y1 - s, 2 * s):
        idx[y:y + s, x0 + s:x1 - s] = 0
        idx[y + s:y + s + 1, x0 + s:x1 - s] = 2
    for bx in (x0 - 2 * s, x1 + s):
        if 0 <= bx < w - s:
            idx[y0:y0 + s, bx:bx + s] = 4
            idx[y0 + s:y0 + 2 * s, bx:bx + s] = 1
    return _render(idx, _tech_cols(_Pal(palette_path)))


def make_scifi_door(palette_path=None, size: tuple[int, int] = (16, 32), variant: int = 0) -> Image.Image:
    """Sliding bulkhead door (16x32, two tiles tall) in a hull frame: two leaves split down the middle,
    a hazard-striped lintel and a status light; variant 1 shows the light in its second color."""
    w, h = size
    s = _scale(w, h // 2)
    top = _hull_idx(w, min(h, w), 0, "scifi_door")
    idx = np.vstack([top] * (-(-h // top.shape[0])))[:h].copy()
    fx0, fx1, fy0 = 1 * s, w - 1 * s, 4 * s
    idx[fy0:h, fx0:fx1] = 1
    idx[fy0, fx0:fx1] = 0
    idx[fy0:h, fx0] = 3
    idx[fy0:h, fx1 - 1] = 0
    for y in range(fy0 + s, fy0 + 3 * s):
        for x in range(fx0 + s, fx1 - s):
            idx[y, x] = 8 if ((x + y) // (2 * s)) % 2 == 0 else 0
    ly0 = fy0 + 3 * s
    mid = w // 2
    idx[ly0:h, fx0 + s:fx1 - s] = 2
    idx[ly0:h, fx0 + s] = 3
    idx[ly0:h, mid - 1] = 1
    idx[ly0:h, mid] = 0
    idx[ly0:h, mid + 1] = 3
    idx[ly0:h, fx1 - s - 1] = 1
    for by in range(ly0 + 4 * s, h - 2 * s, 6 * s):
        idx[by, fx0 + 2 * s:mid - 1] = 1
        idx[by, mid + 2:fx1 - 2 * s] = 1
        idx[by + 1, fx0 + 2 * s:mid - 1] = 3
        idx[by + 1, mid + 2:fx1 - 2 * s] = 3
    ly = ly0 + 6 * s
    idx[ly:ly + 2 * s, fx1 - 4 * s:fx1 - 2 * s] = 6 if variant % 2 == 0 else 8
    idx[h - s:h, :] = 4
    return _render(idx, _tech_cols(_Pal(palette_path)))


def make_scifi_crate(palette_path=None) -> Image.Image:
    """Opaque 16x16 metal cargo crate: bevelled frame, recessed panel with ribs, a hazard corner and a
    status strip (tech ramp; no wood)."""
    rows = [
        "4444444444444443",
        "4333333333333332",
        "4321111111111232",
        "4310000000000132",
        "4310222222220132",
        "4310233333320132",
        "4310222222220132",
        "4310233333320132",
        "4310222222220132",
        "4310233333320132",
        "4310222222220132",
        "4310000000000132",
        "4321111111111232",
        "4377775555666632",
        "4333333333333332",
        "2222222222222221",
    ]
    idx = np.array([[int(ch) for ch in r] for r in rows])
    return _render(idx, _tech_cols(_Pal(palette_path)))


# --------------------------------------------------------------------------- isometric ground and props (T3-5)
#
# Iso ground tiles are 2:1 diamonds (32x16 native; any W x W/2 is synthesized natively) laid out on
# Godot's diamond-down lattice. A pixel belongs to the diamond when |2x+1-W|/W + |2y+1-H|/H <= 1, which
# for even W, H = W/2 assigns every pixel of the plane to exactly one tile: diamonds meet without gaps or
# overlaps, and no tile draws a contour, so a field of them reads as ground, not as a diamond grid.


def _iso_mask(w: int, h: int, inset: float = 0.0) -> np.ndarray:
    ys, xs = np.mgrid[0:h, 0:w].astype(float)
    return np.abs(2 * xs + 1 - w) / w + np.abs(2 * ys + 1 - h) / h <= 1.0 - inset


def _iso_size(size) -> tuple[int, int]:
    w, h = size if size is not None else (32, 16)
    if w != 2 * h or w % 4:
        raise InputError(f"iso ground tiles are 2:1 with a width divisible by 4 (32x16, 40x20, 64x32), "
                         f"got {w}x{h}", param="size")
    return w, h


def make_iso_grass(palette_path=None, size: tuple[int, int] | None = None, variant: int = 0) -> Image.Image:
    """Isometric grass diamond (seamless on the iso lattice, no contour): a calm field with sparse blade
    marks drawn upright in screen space; light variants add a tuft, feature variants flowers."""
    w, h = _iso_size(size)
    pal = _Pal(palette_path)
    s = 1 if w < 64 else 2
    idx = np.full((h, w), 2, int)
    occ = ~_iso_mask(w, h, inset=2.5 / h)
    cls = variant_class("iso_grass", variant) or "calm"
    t = f"iso_grass.{w}x{h}"
    area = (w * h / 2) / 256.0
    for name, spacing, table, boost in (("flower", 6.0, {"feature": (1, 1)}, 1.0),
                                        ("tuft", 6.0, {"light": (1, 2), "feature": (0, 1)}, 1.5),
                                        ("mark", 4.0, {"calm": (2, 3), "light": (1, 2), "feature": (1, 2)}, 2.5),
                                        ("lite", 5.0, {"calm": (1, 2), "light": (0, 1), "feature": (0, 1)}, 2.0)):
        n = _count(cls, table, t + name, variant, area * (boost if s > 1 else 1.0))
        if n:
            _place(idx, occ, _macro_sites(t + "." + name, variant, w, h, spacing * s), _GRASS[s][name], n, 0,
                   t + name, variant, gap=1)
    idx = _tidy(idx, 2)
    idx[~_iso_mask(w, h)] = -1
    return _render(idx, list(pal.ramp("foliage", 5)) + _flower_colors(pal, variant))


def make_iso_paving(palette_path=None, size: tuple[int, int] | None = None, variant: int = 0) -> Image.Image:
    """Isometric paving diamond (seamless on the iso lattice, no contour): big flagstones in a running bond
    along the iso axes (two courses per tile, every other one offset by half a stone; the joints run through
    the tile, never along its border), each stone lit on its upper edge; light variants crack a stone,
    feature variants put moss in a joint."""
    w, h = _iso_size(size)
    pal = _Pal(palette_path)
    cls = variant_class("iso_paving", variant) or "calm"
    ys, xs = np.mgrid[-1:h + 1, -1:w + 1].astype(float) + 0.5
    # texture coordinates shifted off the tile grid: every joint runs through the tile, none along its border
    a = (xs - w / 2) / w + (ys - h / 2) / h + 0.5 + 0.125
    b = -(xs - w / 2) / w + (ys - h / 2) / h + 0.5 + 0.25
    j = np.floor(b * 2).astype(int)
    k = np.floor(a * 2 + 0.5 * (j % 2)).astype(int)
    sid = (j % 2) * 2 + (k % 2)
    tones = np.full(4, 2)
    tones[(variant * 3 + 1) % 4] = 3  # one lighter flagstone per tile, in a different place per variant
    stone_tone = tones[sid]
    up = np.roll(sid, 1, 0) != sid
    left = np.roll(sid, 1, 1) != sid
    down = np.roll(sid, -1, 0) != sid
    right = np.roll(sid, -1, 1) != sid
    joint = up | left
    idx = np.where(down | right, np.maximum(stone_tone - 1, 1), stone_tone)
    idx = np.where(joint, 1, idx)
    lit = (np.roll(joint, 1, 0) & ~joint) & ~(down | right)
    idx = np.where(lit, np.minimum(stone_tone + 1, 4), idx)
    idx = idx[1:-1, 1:-1]
    cols = list(pal.ramp("stone", 5)) + [pal.ramp("foliage", 4)[1], pal.ramp("foliage", 4)[2]]
    inner = _iso_mask(w, h, inset=3.0 / h)
    t = f"iso_paving.{w}x{h}"
    if cls in ("light", "feature"):
        cand = [(int(x), int(y)) for y, x in np.argwhere(inner & (idx >= 2))]
        cand.sort(key=lambda p: _pick(t, "crack", variant, *p))
        for (x, y) in cand[:1]:
            if x + 2 < w and y + 1 < h:
                idx[y, x:x + 2] = 1
                idx[y + 1, x + 1:x + 3] = 1
    if cls == "feature":
        jpts = [(int(x), int(y)) for y, x in np.argwhere(inner & (idx == 1))]
        jpts.sort(key=lambda p: _pick(t, "moss", variant, *p))
        for (x, y) in jpts[:2]:
            idx[y, max(0, x - 1):x + 2] = 5
            if y > 0:
                idx[y - 1, x:x + 2] = 6
    idx = _tidy(idx, 2)
    idx[~_iso_mask(w, h)] = -1
    return _render(idx, cols)


def _poly(draw: "ImageDraw.ImageDraw", pts, tone: int) -> None:
    draw.polygon([(round(x), round(y)) for x, y in pts], fill=tone)


def _iso_pt(cx: float, cy: float, u: float, v: float, z: float) -> tuple[float, float]:
    """World (u right-down, v left-down, z up) to screen for a 2:1 projection."""
    return cx + (u - v), cy + (u + v) / 2.0 - z


def _iso_box(w: int, h: int, L: int, H: int, base_y: int, tones=(4, 3, 1), u0: float = 0.0) -> np.ndarray:
    """Index image of an iso box with an L x L footprint and height H whose front corner sits at the
    bottom (`base_y`): top face tone[0], left face tone[1], right face tone[2] (255 = empty)."""
    im = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(im)
    cx = w / 2.0 - 0.5
    cy = base_y - L
    P = lambda u, v, z: _iso_pt(cx, cy, u, v, z)
    _poly(d, [P(L, 0, 0), P(L, L, 0), P(L, L, H), P(L, 0, H)], tones[2])
    _poly(d, [P(0, L, 0), P(L, L, 0), P(L, L, H), P(0, L, H)], tones[1])
    _poly(d, [P(0, 0, H), P(L, 0, H), P(L, L, H), P(0, L, H)], tones[0])
    return np.array(im).astype(int)


def make_iso_crate(palette_path=None) -> Image.Image:
    """Isometric wooden crate (20x21): lit lid, planked left face, shaded right face, dark corner posts."""
    w, h = 20, 21
    a = _iso_box(w, h, 8, 10, h - 2, tones=(3, 2, 1))  # an 8 px footprint leaves the contour 1 px all round
    idx = np.where(a == 255, -1, a)
    ys, xs = np.mgrid[0:h, 0:w]
    face_l = (idx == 2)
    face_r = (idx == 1)
    for yy in range(h):
        if yy % 3 == 0:
            idx[yy][face_l[yy]] = 1
            idx[yy][face_r[yy]] = 0
    top = idx == 3
    idx[top & ((xs + 2 * ys) % 8 < 2)] = 2  # lid planks: unbroken seams along the iso axis
    idx[(idx >= 0) & (np.abs(xs + 0.5 - w / 2) < 0.6)] = 0
    idx = _despeckle(idx, wrap=False, valid=idx >= 0)  # seams clipped by the post or an edge (P2)
    # four distinct tones (lid, two faces, seams): a 3-color wood ramp would put the shaded face on the
    # darkest tone, a second dark line inside the contour (P8)
    return add_outer_outline(_render(idx, _Pal(palette_path).full_ramp("wood", 4, values=4)))


def make_iso_chest(palette_path=None) -> Image.Image:
    """Isometric treasure chest (22x18): lit lid, planked sides, gold bands and lock."""
    w, h = 22, 18
    a = _iso_box(w, h, 9, 6, h - 2, tones=(3, 2, 1))  # 6 px tall: the lid's back corner clears row 0 (P8)
    idx = np.where(a == 255, -1, a)
    ys, xs = np.mgrid[0:h, 0:w]
    gold_band = (idx >= 0) & ((np.abs(xs + 0.5 - (w / 2 - 5)) < 1.0) | (np.abs(xs + 0.5 - (w / 2 + 5)) < 1.0))
    idx[gold_band & (idx == 3)] = 6
    idx[gold_band & (idx == 2)] = 5
    idx[gold_band & (idx == 1)] = 4
    lid_line = (idx >= 0) & (idx <= 2)
    rows = np.nonzero(lid_line.any(1))[0]
    if len(rows):
        y = rows[0] + 2
        idx[y][(idx[y] >= 1) & (idx[y] <= 2)] = 0
    lx = int(w / 2 - 4)
    ly = int(rows[0] + 3) if len(rows) else h // 2
    idx[ly:ly + 2, lx - 1:lx + 1] = 6
    idx = _despeckle(idx, wrap=False, valid=idx >= 0)  # a lid-line stub between a band and the lid (P2)
    cols = list(_Pal(palette_path).ramp("wood", 4)) + list(_Pal(palette_path).ramp("gold", 3))
    return add_outer_outline(_render(idx, cols))


def make_iso_tree(palette_path=None, variant: int = 0) -> Image.Image:
    """Tree for isometric maps (24x34): the `tree` shapes standing on a small 2:1 grass mound."""
    pal = _Pal(palette_path)
    cols = list(pal.full_ramp("foliage", 5)) + list(pal.ramp("wood", 4)) + list(pal.ramp("bone", 3))
    idx = np.full((34, 24), -1, int)
    m = _iso_mask(16, 8)
    mound = np.where(m, 2, -1)
    mound[4:][m[4:]] = 1
    mound[0][m[0]] = 3
    idx[25:33, 4:20] = mound
    tree, _ = _tree_idx(24, 32, variant)
    idx[0:32][tree >= 0] = tree[tree >= 0]
    return add_outer_outline(_render(_fold_rare(idx), cols))


def make_iso_house(palette_path=None) -> Image.Image:
    """Isometric cottage (44x44) with a pitched roof: plaster walls on a timber frame, a door and a lit
    window on the left wall, a gable end with a small window on the right, terracotta roof whose front
    plane is lit and back plane in shade, a ridge cap and eaves that overhang the walls."""
    w, h = 44, 44
    L, Hw, Hr = 18, 13, 8
    cx, cy = w / 2.0 - 0.5, h - 3 - L
    P = lambda u, v, z: _iso_pt(cx, cy, u, v, z)
    im = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(im)
    # tones: 0-2 plaster (bone ramp), 3-6 roof (brick ramp), 7-9 wood, 10-11 glass
    o = 1.25  # eave overhang (the left eave ends 1 px inside the canvas, P8)
    _poly(d, [P(-o, -o, Hw - 1), P(L + o, -o, Hw - 1), P(L + o, L / 2, Hw + Hr), P(-o, L / 2, Hw + Hr)], 4)
    _poly(d, [P(L, 0, 0), P(L, L, 0), P(L, L, Hw), P(L, L / 2, Hw + Hr - 1), P(L, 0, Hw)], 1)
    _poly(d, [P(0, L, 0), P(L, L, 0), P(L, L, Hw), P(0, L, Hw)], 2)
    _poly(d, [P(-o, L / 2, Hw + Hr), P(L + o, L / 2, Hw + Hr), P(L + o, L + o, Hw - 1), P(-o, L + o, Hw - 1)], 6)
    idx = np.array(im).astype(int)
    idx[idx == 255] = -1
    ys, xs = np.mgrid[0:h, 0:w]
    # roof courses on the front plane (tone 6 -> 5 every third row), ridge cap
    front = idx == 6
    idx[front & (ys % 3 == 0)] = 5
    rp = [P(u, L / 2, Hw + Hr) for u in np.linspace(-o, L + o, 60)]
    for (x, y) in rp:
        xi, yi = int(round(x)), int(round(y))
        if 0 <= yi < h and 0 <= xi < w:
            idx[yi, xi] = 3
    back = idx == 4
    idx[back & (ys % 3 == 1)] = 3
    # timber frame: corner posts and the sill of the left wall
    for (u, v) in ((0, L), (L, L), (L, 0)):
        x0, y0 = P(u, v, 0)
        x1, y1 = P(u, v, Hw)
        for y in range(int(round(y1)), int(round(y0)) + 1):
            xi = int(round(x0))
            if 0 <= y < h and 0 <= xi < w and idx[y, xi] in (1, 2):
                idx[y, xi] = 8 if (u, v) == (0, L) else 7
    for t in np.linspace(0, L, 40):
        x, y = P(t, L, Hw)
        xi, yi = int(round(x)), int(round(y))
        if 0 <= yi < h and 0 <= xi < w and idx[yi, xi] == 2:
            idx[yi, xi] = 8
    # door and window on the left wall, a small window in the gable
    def on_left(u0, u1, z0, z1, tone):
        for u in np.linspace(u0, u1, 24):
            for z in np.linspace(z0, z1, 24):
                x, y = P(u, L, z)
                xi, yi = int(round(x)), int(round(y))
                if 0 <= yi < h and 0 <= xi < w and idx[yi, xi] == 2:
                    idx[yi, xi] = tone
    on_left(4, 7.5, 0.5, 8, 7)
    on_left(11, 15, 4, 8, 11)
    on_left(11, 15, 4, 4.9, 10)
    for v in np.linspace(L / 2 - 2, L / 2 + 2, 12):
        for z in np.linspace(Hw + 2, Hw + 5, 12):
            x, y = P(L, v, z)
            xi, yi = int(round(x)), int(round(y))
            if 0 <= yi < h and 0 <= xi < w and idx[yi, xi] == 1:
                idx[yi, xi] = 10
    pal = _Pal(palette_path)
    cols = list(pal.ramp("bone", 3)) + list(pal.ramp("brick", 4)) + list(pal.ramp("wood", 3)) + \
        [pal.ramp("glass", 3)[0], pal.ramp("flame", 4)[3]]
    idx = _despeckle(idx, wrap=False, valid=idx >= 0)
    return add_outer_outline(_render(idx, cols))


MIDNIGHT: RGB = (8, 8, 24)


def _dist(a: RGB, b: RGB) -> float:
    """Perceptually weighted ("redmean") RGB distance."""
    rm = (a[0] + b[0]) / 2.0
    dr, dg, db = a[0] - b[0], a[1] - b[1], a[2] - b[2]
    return (2 + rm / 256.0) * dr * dr + 4 * dg * dg + (2 + (255 - rm) / 256.0) * db * db


def make_hud_portrait(
    src_sprite: str | Image.Image,
    size: tuple[int, int] = (14, 14),
    bg: RGB | RGBA = MIDNIGHT,
    palette_path=None,
) -> Image.Image:
    """Crop the top-center head region of an approved master sprite into a crisp HUD portrait.

    With `palette_path` the backdrop and every non-black sprite pixel are snapped onto that palette.
    """
    cols: list[RGB] | None = None
    if palette_path is not None:
        from .pixelize import palette_colors

        cols = [c for c in dict.fromkeys(tuple(int(v) for v in row) for row in palette_colors(palette_path)) if c != (0, 0, 0)]
        if not cols:
            raise InputError(f"palette {palette_path} has no non-black colors to draw with", param="palette")

    def snap(rgb: RGB) -> RGBA:
        return (*rgb, 255) if cols is None else (*min(cols, key=lambda c: _dist(c, rgb)), 255)

    src = Image.open(src_sprite) if isinstance(src_sprite, (str, os.PathLike)) else src_sprite
    im = src.convert("RGBA")
    bbox = im.getbbox()
    if bbox:
        x0, y0, x1, _ = bbox
        cx = (x0 + x1) // 2
        half = size[0] // 2
        left = max(0, cx - half)
        crop = im.crop((left, max(0, y0), left + size[0], max(0, y0) + size[1]))
    else:
        crop = im.crop((0, 0, size[0], size[1]))
    out = Image.new("RGBA", size, snap(tuple(bg[:3])))
    sp, op = crop.load(), out.load()
    cache: dict[RGB, RGBA] = {}
    for y in range(size[1]):
        for x in range(size[0]):
            r, g, b, a = sp[x, y]
            if a < 128:
                continue
            rgb = (r, g, b)
            if rgb == (0, 0, 0):
                op[x, y] = (0, 0, 0, 255)
            else:
                if rgb not in cache:
                    cache[rgb] = snap(rgb)
                op[x, y] = cache[rgb]
    return out


OUTLINE_MODES = ("dark", "black")


def prop_outline_color(palette=None) -> RGB:
    """The 1px prop contour color (D5): the palette color closest to black that is not #000000 itself, so
    props, characters and generated art share one outline (``#000000`` only when the palette has no other
    dark, e.g. a 1-bit palette). Without a palette the default ``shadow`` ramp's darkest tone."""
    from .ramps import oklab

    if palette is None:
        return tuple(int(v) for v in _material_ramp(None, "shadow", 5)[0])
    from .pixelize import palette_colors

    cols = [tuple(int(v) for v in c) for c in palette_colors(palette)]
    dark = [c for c in dict.fromkeys(cols) if c != (0, 0, 0)]
    if not dark:
        return (0, 0, 0)
    lab = oklab(np.array(dark, float))
    best = int(np.argmin(np.sqrt((lab ** 2).sum(-1))))
    if lab[best, 0] > 0.5:  # a light-only palette: its darkest color would not read as a contour
        return (0, 0, 0)
    return dark[best]


def _recolor_black(im: Image.Image, rgb: RGB) -> Image.Image:
    """Repaint opaque #000000 pixels (a prop's contour, the only black a prop has) with `rgb`."""
    a = np.array(im.convert("RGBA"))
    m = (a[..., 3] >= 128) & (a[..., :3] == 0).all(-1)
    a[m, :3] = rgb
    return Image.fromarray(a, "RGBA")


def _native_terrain_size(kind: str, size: tuple[int, int] | None) -> tuple[int, int]:
    if size is not None:
        return size
    return SIDE_SIZES.get(kind, (16, 16))


def _fixture_size(size):
    return size if size is not None and size[0] >= 16 and size[1] >= 20 else None


# kind -> maker(palette, size, variant, frame); `size` is the requested size (synthesized kinds draw at it,
# fixtures pick their small or big drawing from it, other props ignore it and are scaled afterwards).
_MAKERS = {
    "grass": lambda p, sz, v, f: make_grass(p, sz, v),
    "dirt": lambda p, sz, v, f: make_dirt(p, sz, v),
    "water": lambda p, sz, v, f: make_water(p, f, sz, v),
    "cobble": lambda p, sz, v, f: make_cobble(p, sz, v),
    "brick": lambda p, sz, v, f: make_brick(p, sz, v),
    "scifi_panel": lambda p, sz, v, f: make_scifi_panel(p, sz, v),
    "ground_top": lambda p, sz, v, f: make_ground_top(p, sz, v),
    "ground_fill": lambda p, sz, v, f: make_ground_fill(p, sz, v),
    "wall_back": lambda p, sz, v, f: make_wall_back(p, sz, v),
    "ledge": lambda p, sz, v, f: make_ledge(p, sz, v),
    "ledge_left": lambda p, sz, v, f: make_ledge_left(p, sz, v),
    "ledge_right": lambda p, sz, v, f: make_ledge_right(p, sz, v),
    "chain": lambda p, sz, v, f: make_chain(p, sz, v),
    "pillar": lambda p, sz, v, f: make_pillar(p, sz, v),
    "stair_step": lambda p, sz, v, f: make_stair_step(p, sz, v),
    "stair_step_left": lambda p, sz, v, f: make_stair_step_left(p, sz, v),
    "window_arch": lambda p, sz, v, f: make_window_arch(p, sz, v),
    "door": lambda p, sz, v, f: make_door(p, sz, v),
    "scifi_door": lambda p, sz, v, f: make_scifi_door(p, sz, v),
    "scifi_stair": lambda p, sz, v, f: make_scifi_stair(p, sz, v),
    "scifi_stair_left": lambda p, sz, v, f: make_scifi_stair_left(p, sz, v),
    "catwalk": lambda p, sz, v, f: make_catwalk(p, sz, v),
    "pipe": lambda p, sz, v, f: make_pipe(p, sz, v),
    "vent": lambda p, sz, v, f: make_vent(p, sz, v),
    "hazard_stripe": lambda p, sz, v, f: make_hazard_stripe(p, sz, v),
    "iso_grass": lambda p, sz, v, f: make_iso_grass(p, sz, v),
    "iso_paving": lambda p, sz, v, f: make_iso_paving(p, sz, v),
    "torch": lambda p, sz, v, f: make_torch(p, f, _fixture_size(sz)),
    "sconce": lambda p, sz, v, f: make_sconce(p, f, _fixture_size(sz)),
    "wall_light": lambda p, sz, v, f: make_wall_light(p, f, _fixture_size(sz)),
    "stair_up": lambda p, sz, v, f: make_stair(p, True),
    "stair_down": lambda p, sz, v, f: make_stair(p, False),
    "whip": lambda p, sz, v, f: make_whip(False, p),
    "whip_power": lambda p, sz, v, f: make_whip(True, p),
    "tree": lambda p, sz, v, f: make_tree(p, v),
    "tree_small": lambda p, sz, v, f: make_tree(p, v, (16, 24)),
    "bush": lambda p, sz, v, f: make_bush(p, v),
    "rock": lambda p, sz, v, f: make_rock(p, v),
    "flower": lambda p, sz, v, f: make_flower(p, v),
    "iso_tree": lambda p, sz, v, f: make_iso_tree(p, v),
    "iso_crate": lambda p, sz, v, f: make_iso_crate(p),
    "iso_chest": lambda p, sz, v, f: make_iso_chest(p),
    "iso_house": lambda p, sz, v, f: make_iso_house(p),
    "iso_tile": lambda p, sz, v, f: make_iso_tile(p),
    "scifi_crate": lambda p, sz, v, f: make_scifi_crate(p),
    "coin": lambda p, sz, v, f: make_coin(p),
    "energy_cell": lambda p, sz, v, f: make_energy_cell(p),
    "gate": lambda p, sz, v, f: make_gate(p),
    "signpost": lambda p, sz, v, f: make_signpost(p),
    "knife": lambda p, sz, v, f: make_knife(p),
    "sword": lambda p, sz, v, f: make_sword(p),
    "flask": lambda p, sz, v, f: make_flask(p),
    "potion": lambda p, sz, v, f: make_potion(p),
    "shard": lambda p, sz, v, f: make_shard(p),
    "gem": lambda p, sz, v, f: make_gem(p),
    "heart": lambda p, sz, v, f: make_heart(p),
    "crate": lambda p, sz, v, f: make_crate(p),
    "chest": lambda p, sz, v, f: make_chest(p),
    "platform": lambda p, sz, v, f: make_platform(p),
}
# Synthesized natively at the requested size (terrain, side-view pieces, the sci-fi kit's tiles, iso ground).
_SYNTH_KINDS = TERRAIN_KINDS + SIDE_KINDS + ISO_GROUND_KINDS + (
    "scifi_door", "scifi_stair", "scifi_stair_left", "catwalk", "pipe", "vent", "hazard_stripe")
# Kinds drawn without a contour (terrain, wall-mounted tiles, opaque crates); every other prop gets one.
_NO_OUTLINE = set(_SYNTH_KINDS) | {"gate", "crate", "scifi_crate", "hud_portrait"}


def _kind_view(kind: str) -> str:
    if kind in ISO_GROUND_KINDS:
        return "iso"
    if kind in SIDE_KINDS or kind in ("scifi_door", "scifi_stair", "scifi_stair_left", "catwalk", "pipe", "vent",
                                      "hazard_stripe"):
        return "side"
    if kind in TERRAIN_KINDS:
        return "top"
    return "prop"


def generate_tile_image(
    kind: str,
    palette=None,
    size: tuple[int, int] | None = None,
    source: Image.Image | None = None,
    variant: int = 0,
    outline: str = "dark",
) -> tuple[Image.Image, list[tuple[str, Image.Image]], dict]:
    """Synthesize a tile/prop in memory and return `(primary_image, extra_frames, meta)`.

    `palette` is a bundled palette name, a palette file path or a color list / array; `source` is the
    sprite a ``hud_portrait`` is cut from; `variant` picks one of a kind's interchangeable variants (any
    integer; :data:`VARIANT_KINDS` only, ignored by the other props). Weighted terrains classify their
    variants calm / light / feature (:func:`variant_class`).

    `outline` (props only, D5): ``"dark"`` draws the 1px contour in the palette's dark
    (:func:`prop_outline_color`), ``"black"`` in ``#000000``.

    `extra_frames` is a list of `(suffix, image)` for animated kinds (e.g. `[("_2", frame2)]` for
    `sconce` / `torch` / `wall_light` / `water`), empty otherwise. Terrain, side-view kinds, the sci-fi
    kit's tiles, iso ground and ``hud_portrait`` are synthesized natively at `size` (a 32x32 terrain doubles
    the feature scale instead of upscaling); wall fixtures have a small (16 px tiles) and a big (32 px
    tiles) drawing; other props are drawn at their native size and scaled with nearest-neighbor.
    """
    palette_path = palette
    if kind not in TILE_KINDS:
        raise InputError(f"unknown tile kind '{kind}'; choose from {', '.join(TILE_KINDS)}", param="kind")
    if outline not in OUTLINE_MODES:
        raise InputError(f"outline must be one of {', '.join(OUTLINE_MODES)}, got {outline!r}", param="outline")
    size = check_size(size)
    if isinstance(variant, bool) or not isinstance(variant, (int, np.integer)) or variant < 0:
        raise InputError(f"variant must be a non-negative integer, got {variant!r}", param="variant")
    variant = int(variant)
    native_synth = kind in _SYNTH_KINDS
    tsize = None
    if native_synth:
        tsize = _native_terrain_size(kind, size)
        if min(tsize) < 8:
            raise InputError(f"{kind} needs a size of at least 8x8, got {tsize[0]}x{tsize[1]}", param="size")

    extras: list[tuple[str, Image.Image]] = []
    if kind == "hud_portrait":
        if source is None:
            raise InputError("hud_portrait requires a source sprite (--source master.png)", param="source")
        im = make_hud_portrait(source, size or (14, 14), palette_path=palette_path)
    else:
        make = _MAKERS[kind]
        im = make(palette_path, tsize if native_synth else size, variant, 0)
        if kind in ANIMATED_KINDS:
            extras.append(("_2", make(palette_path, tsize if native_synth else size, variant, 1)))

    outlined = kind not in _NO_OUTLINE
    oc = None
    if outlined:
        oc = (0, 0, 0) if outline == "black" else prop_outline_color(palette_path)
        if oc != (0, 0, 0):
            im = _recolor_black(im, oc)
            extras = [(sfx, _recolor_black(fr, oc)) for sfx, fr in extras]

    native = [im.width, im.height]
    if size is not None and im.size != size:
        im = im.resize(size, Image.NEAREST)
        extras = [(sfx, fr.resize(size, Image.NEAREST)) for sfx, fr in extras]

    meta = {
        "kind": kind,
        "size": [im.width, im.height],
        "native_size": native,
        "palette": os.fspath(palette_path) if isinstance(palette_path, (str, os.PathLike)) else None,
        "animated": bool(extras),
        "frames": 1 + len(extras),
        "frame_suffixes": [""] + [sfx for sfx, _ in extras],
        "variant": variant if kind in VARIANT_KINDS else None,
        "variant_class": variant_class(kind, variant),
        "seamless": SEAMLESS_AXES.get(kind, ""),
        "view": _kind_view(kind),
        "outline": (outline if outlined else None),
        "outline_color": ("#%02x%02x%02x" % tuple(oc)) if oc is not None else None,
    }
    return im, extras, meta


def generate_tile(
    kind: str,
    out_path: str,
    palette_path=None,
    size: tuple[int, int] | None = None,
    source: str | None = None,
    variant: int = 0,
    variants: int = 1,
    outline: str = "dark",
    shadow: bool = False,
) -> dict:
    """Generate a tile/prop and write it to `out_path` (plus `<stem>_2.png` for animated kinds).

    With ``variants=N`` (terrain and side-view kinds) N interchangeable variants `variant` ..
    `variant + N - 1` are written: the first to `out_path`, the others to `<stem>_v1.png` ..
    `<stem>_v{N-1}.png` (animated frames of variant k to `<stem>_v{k}_2.png`).

    Weighted terrains report each written variant's ``weights`` (relative probabilities, the 60/25/15
    calm / light / feature mix) and ``classes``. `outline` is the prop contour (``"dark"`` or
    ``"black"``). With `shadow` (props in :data:`SHADOW_KINDS`) a contact-shadow decal is also written to
    `<stem>_shadow.png` (``shadow`` in the report): place it at the prop's top-left, under the prop.

    Returns `{"out", "files", "kind", "size", ...}` where `files` lists EVERY PNG written.
    """
    if kind not in TILE_KINDS:
        raise InputError(f"unknown tile kind '{kind}'; choose from {', '.join(TILE_KINDS)}", param="kind")
    if not str(out_path).lower().endswith(".png"):
        raise InputError(f"tile output must be a .png file, got {out_path!r}", param="out")
    if isinstance(variants, bool) or not isinstance(variants, int) or variants < 1:
        raise InputError(f"variants must be a positive integer, got {variants!r}", param="variants")
    if variants > 1 and kind not in VARIANT_KINDS:
        raise InputError(f"{kind} has no variants; variants apply to {', '.join(VARIANT_KINDS)}", param="variants")
    if shadow and kind not in SHADOW_KINDS:
        raise InputError(f"{kind} has no contact shadow; shadows apply to {', '.join(SHADOW_KINDS)}", param="shadow")
    if variants > 64:
        raise InputError("at most 64 variants per call", param="variants")
    src_image = None
    if kind == "hud_portrait":
        if not source:
            raise InputError("hud_portrait requires a source sprite (--source master.png)", param="source")
        with Image.open(require_file(source, "source sprite")) as im:
            src_image = im.convert("RGBA")

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    stem, ext = os.path.splitext(out_path)
    files: list[str] = []
    meta: dict = {}
    for k in range(variants):
        im, extras, meta_k = generate_tile_image(kind, palette_path, size, src_image, variant + k, outline=outline)
        if k == 0:
            meta = meta_k
        base = out_path if k == 0 else f"{stem}_v{k}{ext or '.png'}"
        im.save(base)
        files.append(base)
        bstem, bext = os.path.splitext(base)
        for suffix, frame in extras:
            fp = f"{bstem}{suffix}{bext or '.png'}"
            frame.save(fp)
            files.append(fp)
        if shadow and k == 0:
            shadow_path = f"{stem}_shadow{ext or '.png'}"
            make_shadow(im, kind, palette_path).save(shadow_path)
            files.append(shadow_path)
    weights = variant_weights(kind, variants, variant)
    return {
        "out": out_path,
        "files": files,
        "kind": kind,
        "size": meta["size"],
        "animated": meta["animated"],
        "frames": meta["frames"],
        "variant": meta["variant"],
        "variants": variants,
        "seamless": meta["seamless"],
        "view": meta["view"],
        "weights": weights,
        "classes": [variant_class(kind, variant + k) for k in range(variants)],
        "outline": meta["outline"],
        "outline_color": meta["outline_color"],
        "shadow": f"{stem}_shadow{ext or '.png'}" if shadow else None,
    }
