"""mode8.tile: procedural pixel-art terrain, side-view level pieces, props, weapons and HUD portraits.

Terrain is built from clusters, not scattered pixels: tileable low-frequency masses for shadow, features
placed by Poisson-disc sampling on the torus (so nothing repeats as a lattice), shapes of 3+ pixels and
one light direction (top-left). Every material is shaded from a named ramp of the palette
(:mod:`mode8.ramps`): bricks use the palette's ``brick`` ramp, grass its ``foliage`` ramp, and so on,
never colors picked by luminance rank across the whole palette.

Kinds
-----
* Top-down terrain (seamless on both axes, opaque, no ``#000000``): ``grass``, ``dirt``, ``water``
  (2 frames), ``cobble``, ``brick``, ``scifi_panel``. Each has interchangeable variants (`variant`
  seed) and is synthesized natively at any size from 8x8 up (16x16 default; 32x32 doubles the feature
  scale, so one art pixel stays one screen pixel).
* Side-view level pieces (platformers): ``ground_top`` (grass lip over earth, seamless left/right),
  ``ground_fill`` (earth, seamless), ``wall_back`` (dark low-contrast background masonry, seamless),
  ``ledge`` (one-way stone slab, seamless left/right), ``pillar`` (seamless top/bottom),
  ``stair_step`` (one unit that stacks diagonally into a staircase), ``window_arch``, ``door`` (16x32).
  Side-view pieces are drawn for side view; a top-down slab is never a platformer floor.
* Props (transparent, crisp 1px ``#000000`` outer outline): weapons, pickups, furniture, ``tree``,
  ``iso_tile`` (2:1 dimetric floor diamond) and wall fixtures (``sconce``, ``torch``) that carry a
  bracket so they visibly attach to a wall.

Palette contract: with a palette every color comes from that palette; pure ``#000000`` appears only as
a prop's 1px outer outline. Without a palette Mode 8's default material ramps are used.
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
SIDE_KINDS = ("ground_top", "ground_fill", "wall_back", "ledge", "pillar", "stair_step", "window_arch", "door")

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
) + SIDE_KINDS

# Kinds that emit a second animation frame (written as `<stem>_2.png`).
ANIMATED_KINDS = ("sconce", "torch", "water")

# Kinds whose look depends on the `variant` seed (each variant is an interchangeable tile).
VARIANT_KINDS = TERRAIN_KINDS + SIDE_KINDS

# Axes on which a kind repeats seamlessly: "xy" both, "x" left/right, "y" top/bottom, "" none.
SEAMLESS_AXES = {
    "grass": "xy", "dirt": "xy", "water": "xy", "cobble": "xy", "brick": "xy", "scifi_panel": "xy",
    "ground_top": "x", "ground_fill": "xy", "wall_back": "xy", "ledge": "x", "pillar": "y",
    "stair_step": "", "window_arch": "", "door": "", "crate": "",
}

# Native sizes of the side-view pieces at scale 1.
SIDE_SIZES = {"door": (16, 32)}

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


# --------------------------------------------------------------------------- top-down terrain

# Stamps: digits are tone indices into a 5-tone ramp (0 darkest .. 4 lightest), '.' keeps the pixel.
_TUFTS = (["3.3.3", ".333.", "..3..", ".100."], ["3.3.3", ".333.", "..3..", ".100."], ["3.3", ".3.", "100"])
_TUFTS_BIG = (["3...3...3", ".3..3..3.", ".3.333.3.", "..33333..", "...333...", "..10001.."],
              ["..3...3..", "3..3.3..3", ".3.333.3.", "..33333..", ".1000001."],
              ["3.3.3", ".333.", "..3..", ".100."])
_PEBBLES = (["44.", "433", ".00"], ["44", "33", "00"], [".44.", "4333", ".000"])
_HOLES = (["00", ".0"], ["0.", "00"], ["000"])
_CRESTS = (["3333", "1..1"], [".333", "3..."], ["333.", "...3"], ["33333", "1...1"])


def _grass_idx(w: int, h: int, variant: int) -> np.ndarray:
    s = _scale(w, h)
    idx = np.full((h, w), 2, dtype=int)
    idx[_patches(w, h, "grass", variant, 7.5 * s, 2.4 * s, 1.3)] = 1
    tufts = _TUFTS if s == 1 else _TUFTS_BIG
    half = max(len(t[0]) for t in tufts) // 2
    tall = max(len(t) for t in tufts)
    for (x, y) in _feature_points("grass.tuft", variant, w, h, 7.0 * s, (-half, -1, half, tall - 2)):
        t = tufts[int(_pick("grass.tuft", x, y) * len(tufts))]
        _stamp(idx, x - len(t[0]) // 2, y - 1, t)
    return _despeckle(idx)


def make_grass(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Seamless grass: soft shadow clumps and lit blade tufts from the palette's foliage ramp."""
    w, h = size
    return _render(_grass_idx(w, h, variant), _Pal(palette_path).ramp("foliage", 5))


def _dirt_idx(w: int, h: int, variant: int, tag: str = "dirt") -> np.ndarray:
    s = _scale(w, h)
    idx = np.full((h, w), 2, dtype=int)
    idx[_patches(w, h, tag, variant, 7.0 * s, 2.2 * s, 1.2)] = 1
    lite = _patches(w, h, tag + ".lite", variant, 9.0 * s, 1.6 * s, 1.4)
    idx[lite & (idx == 2)] = 3
    for (x, y) in _feature_points(tag + ".pebble", variant, w, h, 6.0 * s, (0, 0, 3, 2), limit=3 * s * s):
        _stamp(idx, x, y, _PEBBLES[int(_pick(tag, "p", x, y) * len(_PEBBLES))])
    for (x, y) in _feature_points(tag + ".hole", variant, w, h, 6.5 * s, (0, 0, 2, 1), limit=2 * s * s):
        _stamp(idx, x, y, _HOLES[int(_pick(tag, "h", x, y) * len(_HOLES))])
    return _despeckle(idx)


def make_dirt(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Seamless packed earth: darker mottling, a few lit pebbles and small holes (earth ramp)."""
    w, h = size
    return _render(_dirt_idx(w, h, variant), _Pal(palette_path).ramp("earth", 5))


def make_water(palette_path=None, frame: int = 0, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Seamless water: deep horizontal swells, wave crests that drift 1px between the two frames."""
    w, h = size
    s = _scale(w, h)
    idx = np.full((h, w), 2, dtype=int)
    idx[_patches(w, h, "water", variant, 7.0 * s, 3.0 * s, 2.2)] = 1
    for (x, y) in _feature_points("water.crest", variant, w, h, 5.0 * s, (-1, 0, 5, 1)):
        c = _CRESTS[int(_pick("water.crest", x, y) * len(_CRESTS))]
        drift = 1 if _pick("water.drift", x, y) < 0.5 else -1
        _stamp(idx, x + drift * frame, y, c)
    for (x, y) in _feature_points("water.glint", variant, w, h, 9 * s, (0, 0, 1, 0), limit=2 * s):
        if (int(_pick("water.glint", x, y) * 2) + frame) % 2 == 0:
            _stamp(idx, x, y, ["44"])
    return _render(_despeckle(idx), _Pal(palette_path).ramp("water", 5))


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
    return _despeckle(idx)


def make_brick(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Seamless running-bond brick: 8x4 bricks (16x8 at 32 px), lit top edges, varied faces, chips.

    Sizes that are multiples of 8 (width) and 4 (height) tile cleanly.
    """
    w, h = size
    return _render(_brick_idx(w, h, variant), _Pal(palette_path).ramp("brick", 5))


def make_scifi_panel(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Seamless hull plate: bevelled seams; variants add vents, an inset light, rivets or a light strip."""
    w, h = size
    s = _scale(w, h)
    pal = _Pal(palette_path)
    glow = pal.ramp("energy", 3)
    cols = list(pal.ramp("tech", 5)) + [glow[1], glow[2]]
    idx = np.full((h, w), 2, int)
    # Plate seam: a dark groove on the first row/column, the lit bevel just inside it, a soft shadow
    # on the far side, so neighbouring plates meet in one groove and the wrap is seamless.
    idx[h - 1, :] = 1
    idx[:, w - 1] = 1
    idx[1, 1:] = 3
    idx[1:, 1] = 3
    idx[1, w - 1] = 2
    idx[h - 1, 1] = 2
    idx[0, :] = 0
    idx[:, 0] = 0
    kind = variant % 4
    if kind == 0:  # vent slots and a status light
        for i in range(3):
            y = 4 * s + i * 3 * s
            if y + 1 < h - 2:
                idx[y, 4 * s:w - 4 * s] = 0
                idx[y + 1, 4 * s:w - 4 * s] = 3
        idx[2 * s + 1, w - 6 * s:w - 4 * s] = 6
        idx[2 * s, w - 6 * s:w - 4 * s] = 5
    elif kind == 1:  # inset sub-panel with a status light
        a, b = 3 * s, w - 4 * s
        c, d = 3 * s, h - 4 * s
        idx[c:d + 1, a] = 1
        idx[c, a:b + 1] = 1
        idx[c:d + 1, b] = 3
        idx[d, a:b + 1] = 3
        idx[c, b] = 2
        idx[d, a] = 2
        idx[6 * s:6 * s + 2, 6 * s:w - 7 * s] = 5
        idx[6 * s, 6 * s:6 * s + 2] = 6
    elif kind == 2:  # rivets and a cross seam
        for (x, y) in ((2, 2), (w - 4, 2), (2, h - 4), (w - 4, h - 4)):
            idx[y, x:x + 2] = 3
            idx[y + 1, x:x + 2] = 1
        idx[h // 2, 2:w - 2] = 1
        idx[h // 2 + 1, 2:w - 2] = 3
    else:  # light strip
        idx[h // 2 - 1:h // 2 + 1, 4 * s:w - 4 * s] = 1
        idx[h // 2 - 1, 5 * s:w - 5 * s] = 5
        idx[h // 2, 5 * s:w - 5 * s] = 6
    return _render(idx, cols)


# --------------------------------------------------------------------------- side-view pieces


def _ground_fill_idx(w: int, h: int, variant: int) -> np.ndarray:
    """Underground earth (earth ramp tones 0-3): darker than top-down dirt so the grass lip pops."""
    s = _scale(w, h)
    idx = np.full((h, w), 1, dtype=int)
    idx[_patches(w, h, "ground_fill", variant, 8.0 * s, 2.6 * s, 2.4, jitter=0.5)] = 0  # soft strata
    lite = _patches(w, h, "ground_fill.lite", variant, 10.0 * s, 1.6 * s, 2.0)
    idx[lite & (idx == 1)] = 2
    small = (["33", "20"], ["332", ".00"], ["3", "2", "0"])
    for (x, y) in _feature_points("ground_fill.stone", variant, w, h, 8.0 * s, (0, 0, 2, 2), limit=2 * s * s):
        _stamp(idx, x, y, small[int(_pick("ground_fill.stone", x, y) * len(small))])
    return _despeckle(idx)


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


def make_ledge(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """One-way stone ledge: lit top edge, slab face with joints, dark underside; transparent below."""
    w, h = size
    s = _scale(w, h)
    rng = _rng("ledge", variant, w, h)
    idx = np.full((h, w), -1, int)
    t = 6 * s
    idx[0:s, :] = 4
    idx[s:2 * s, :] = 3
    idx[2 * s:t - s, :] = 2
    idx[t - s:t, :] = 1
    for j in range(0, w, 8 * s):
        jx = (j + 7 * s + (variant % 2) * 4 * s) % w
        idx[s:t, jx] = 1
        idx[s:t - s, (jx + 1) % w] = 3
    for (x, _y) in _poisson(w, 1, 5 * s, rng, limit=2):
        idx[t, x] = 1  # small drips of the underside
        idx[t, (x + 1) % w] = 1
    idx = _despeckle(idx, wrap=True, valid=idx >= 0)
    return _render(idx, _Pal(palette_path).ramp("stone", 5))


def make_pillar(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0) -> Image.Image:
    """Side-view stone column segment (seamless top/bottom), lit from the left."""
    w, h = size
    s = _scale(w, h)
    cw = 10 * s
    x0 = (w - cw) // 2
    idx = np.full((h, w), -1, int)
    prof = [1, 4, 3, 3, 2, 2, 2, 1, 1, 0]
    for i in range(cw):
        idx[:, x0 + i] = prof[min(len(prof) - 1, i * len(prof) // cw)]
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


def make_stair_step(palette_path=None, size: tuple[int, int] = (16, 16), variant: int = 0,
                    facing: str = "right") -> Image.Image:
    """One staircase unit: a full-height block on the right and a half-height step on the left.

    Placed on a diagonal (each next unit one tile right and one tile up) the units form a continuous
    staircase with even half-tile steps; fill under it with `ground_fill` or `wall_back`.
    `facing="left"` draws the unit for a staircase rising to the left (mirrored, still lit from the
    top-left: its risers face right and fall into shade).
    """
    if facing not in ("right", "left"):
        raise InputError(f"facing must be 'right' or 'left', got {facing!r}", param="facing")
    w, h = size
    s = _scale(w, h)
    hw, hh = w // 2, h // 2
    idx = np.full((h, w), -1, int)
    solid = np.zeros((h, w), bool)
    solid[:, hw:] = True
    solid[hh:, :] = True
    brick = _brick_idx(w, h, variant + 11, 8 * s, 4 * s)
    idx[solid] = np.clip(brick[solid], 1, 3)
    for (y0, xa, xb) in ((0, hw, w), (hh, 0, hw)):
        idx[y0, xa:xb] = 4
        idx[y0 + s, xa:xb] = 3
    riser = 3 if facing == "right" else 1
    idx[hh + 1:, 0] = riser
    idx[1:hh, hw] = riser
    idx[hh + 2:hh + 2 + s, 1:hw] = np.minimum(idx[hh + 2:hh + 2 + s, 1:hw], 2)
    idx[hh - 1, :hw] = -1
    if facing == "left":
        idx = idx[:, ::-1].copy()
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


_SIDE_MAKERS = {
    "ground_top": make_ground_top,
    "ground_fill": make_ground_fill,
    "wall_back": make_wall_back,
    "ledge": make_ledge,
    "pillar": make_pillar,
    "stair_step": make_stair_step,
    "window_arch": make_window_arch,
    "door": make_door,
}
_TERRAIN_MAKERS = {
    "grass": make_grass,
    "dirt": make_dirt,
    "cobble": make_cobble,
    "brick": make_brick,
    "scifi_panel": make_scifi_panel,
}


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


def _pixmap(rows: list[str], pal: _Pal, outline: bool = True) -> Image.Image:
    h, w = len(rows), max(len(r) for r in rows)
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    px = im.load()
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch == "." or ch == " ":
                continue
            mat, n, i = _LEGEND[ch]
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


_FLAMES = (
    ["....F...",
     "...Fy...",
     "..FFyF..",
     "..FyyF..",
     ".FyYYyF.",
     ".FyYYyF.",
     ".fFyyFf.",
     "..fFFf..",
     "...ff..."],
    ["...F....",
     "...yF...",
     "..FyFF..",
     "..FyyF..",
     ".FyYyyF.",
     ".FyYYyF.",
     ".fFYyFf.",
     "..fFFf..",
     "...ff..."],
)


def _blit(canvas: list[list[str]], rows: list[str], x: int, y: int) -> None:
    for dy, row in enumerate(rows):
        for dx, ch in enumerate(row):
            if ch != "." and 0 <= y + dy < len(canvas) and 0 <= x + dx < len(canvas[0]):
                canvas[y + dy][x + dx] = ch


def _grid(w: int, h: int) -> list[list[str]]:
    return [["."] * w for _ in range(h)]


def _rows(canvas: list[list[str]]) -> list[str]:
    return ["".join(r) for r in canvas]


def make_sconce(palette_path=None, frame: int = 0) -> Image.Image:
    """Wall sconce: riveted back plate (it hangs on the wall), iron arm and cup, two-frame flame."""
    c = _grid(12, 20)
    _blit(c, [
        "..ddccbb..",
        "..cbbbba..",
        "...cbba...",
        "....cb....",
        "....cb....",
        "..ddcccb..",
        "..dcbbba..",
        "..cbbbba..",
        "..cbbbba..",
        "..baaaaa..",
    ], 1, 9)
    _blit(c, _FLAMES[frame % 2], 2, 1)
    return _pixmap(_rows(c), _Pal(palette_path))


def make_torch(palette_path=None, frame: int = 0) -> Image.Image:
    """Wall torch: wooden shaft held by an iron ring bracket on a wall plate, two-frame flame."""
    c = _grid(10, 22)
    _blit(c, [
        ".dddccc.",
        "..dbbb..",
        "...Wu...",
        "...Wu...",
        "..ddcc..",
        "..bbaa..",
        "...Wu...",
        "...Wu...",
        ".ddccbb.",
        ".dbbbba.",
        ".baaaaa.",
        "...uu...",
    ], 1, 9)
    _blit(c, _FLAMES[frame % 2], 1, 1)
    return _pixmap(_rows(c), _Pal(palette_path))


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


def make_platform(palette_path=None) -> Image.Image:
    """Floating stone platform (side view): lit top edge, slab face with a joint, two corbels."""
    rows = [
        "................",
        "4444444444444444",
        "3333333423333333",
        "3333333423333333",
        "2222222312222222",
        "2222222312222222",
        "1111111111111111",
        "................",
        "................",
        "................",
    ]
    return _pixmap(rows, _Pal(palette_path))


def make_stair(palette_path=None, up_right: bool = True) -> Image.Image:
    """Staircase prop: four 4 px stone steps with lit treads and risers, rising right (or left)."""
    w = h = 16
    c = _grid(w, h)
    for x in range(1, w - 1):
        top = 12 - 3 * (x // 4)
        for y in range(top, h - 1):
            k = y - top
            ch = "4" if k == 0 else "3" if k == 1 else "2"
            if x % 4 == 0:
                ch = "4" if k == 0 else "3"
            if y == h - 2:
                ch = "1"
            elif x == w - 2:
                ch = "1" if k else "3"
            c[y][x] = ch
    rows = _rows(c)
    if not up_right:
        # Mirror, then re-light from the top-left: risers face right (shade), the tall back edge
        # now on the left catches the light.
        rows = [r[::-1] for r in rows]
        out = []
        for y, r in enumerate(rows):
            r = list(r)
            for x, ch in enumerate(r):
                if ch == ".":
                    continue
                tread = y == 0 or rows[y - 1][x] == "."
                if x == 1 and not tread and y < h - 2:
                    r[x] = "3"
                elif (w - 1 - x) % 4 == 0 and not tread and y < h - 2:
                    r[x] = "1"
            out.append("".join(r))
        rows = out
    return _pixmap(rows, _Pal(palette_path))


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
    """Braided leather whip (or, with `power`, a chain whip with a spiked morning-star tip)."""
    w, h = (48, 12) if power else (36, 10)
    c = _grid(w, h)
    mid = h // 2
    _blit(c, ["UUWW", "wwuu"], 1, mid - 1)
    _blit(c, ["dd", "bb"], 5, mid - 1)
    x = 7
    end = w - (10 if power else 4)
    k = 0
    while x < end - 1:
        if power:
            _blit(c, ["ddc", "bbb"] if k % 2 == 0 else ["c", "b"], x, mid - 1)
            x += 3 if k % 2 == 0 else 1
        else:
            _blit(c, ["jj", "HH"] if k % 2 == 0 else ["HH", "hh"], x, mid - 1)
            x += 2
        k += 1
    if power:
        _blit(c, ["c" * max(1, w - 8 - x), "b" * max(1, w - 8 - x)], x, mid - 1)  # rod into the ball
        _blit(c, [
            "...Q...",
            "..QGg..",
            ".QGGgq.",
            "QGGggqq",
            ".Ggggq.",
            "..gqq..",
            "...q...",
        ], w - 9, mid - 3)
    else:
        _blit(c, ["HH"], x, mid - 1)
        _blit(c, ["hh"], x + 1, mid)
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


def make_tree(palette_path=None) -> Image.Image:
    """24x32 round tree: clustered leaf masses lit from the top-left, shaded underside, bark trunk."""
    w, h = 24, 32
    pal = _Pal(palette_path)
    leaf = pal.ramp("foliage", 5)
    wood = pal.ramp("wood", 4)
    cols = list(leaf) + list(wood)  # 0-4 leaf, 5-8 wood
    idx = np.full((h, w), -1, int)
    # trunk and root flare
    for y in range(17, 30):
        idx[y, 10:14] = [7, 8, 6, 5]
    idx[29, 8:16] = [6, 7, 7, 6, 6, 6, 5, 5]
    idx[28, 9] = 6
    idx[28, 14] = 5
    idx[20, 10] = 6
    idx[24, 12] = 5
    # canopy: lit spheres
    blobs = [(11.5, 9.0, 7.6), (6.5, 12.5, 5.0), (16.5, 12.5, 5.0), (11.5, 15.0, 6.0), (8.5, 6.0, 4.0), (14.5, 6.5, 4.2)]
    ys, xs = np.mgrid[0:h, 0:w].astype(float)
    best = np.full((h, w), -1.0)
    shade = np.zeros((h, w))
    for (bx, by, r) in blobs:
        d2 = ((xs - bx) ** 2 + (ys - by) ** 2) / (r * r)
        inside = d2 <= 1.0
        z = np.sqrt(np.clip(1 - d2, 0, 1))
        nx, ny = (xs - bx) / r, (ys - by) / r
        lam = (-nx * 0.55 - ny * 0.65 + z * 0.52)
        upd = inside & (z > best - 0.05)
        shade = np.where(upd, lam, shade)
        best = np.where(upd, np.maximum(best, z), best)
    canopy = best >= 0
    tone = np.digitize(shade, [-0.05, 0.25, 0.55, 0.8])
    idx[canopy] = tone[canopy]
    # rim between overlapping blobs reads as a darker crease
    idx = _despeckle(idx, wrap=False, valid=idx >= 0)
    return add_outer_outline(_render(idx, cols))


_PROP_MAKERS = {
    "iso_tile": make_iso_tile,
    "tree": make_tree,
    "coin": make_coin,
    "energy_cell": make_energy_cell,
    "gate": make_gate,
    "signpost": make_signpost,
    "knife": make_knife,
    "sword": make_sword,
    "flask": make_flask,
    "potion": make_potion,
    "shard": make_shard,
    "gem": make_gem,
    "heart": make_heart,
    "crate": make_crate,
    "chest": make_chest,
    "platform": make_platform,
}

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


def _native_terrain_size(kind: str, size: tuple[int, int] | None) -> tuple[int, int]:
    if size is not None:
        return size
    return SIDE_SIZES.get(kind, (16, 16))


def generate_tile_image(
    kind: str,
    palette=None,
    size: tuple[int, int] | None = None,
    source: Image.Image | None = None,
    variant: int = 0,
) -> tuple[Image.Image, list[tuple[str, Image.Image]], dict]:
    """Synthesize a tile/prop in memory and return `(primary_image, extra_frames, meta)`.

    `palette` is a bundled palette name, a palette file path or a color list / array; `source` is the
    sprite a ``hud_portrait`` is cut from; `variant` picks one of a terrain's interchangeable variants
    (any integer; terrain and side-view kinds only, ignored by props).

    `extra_frames` is a list of `(suffix, image)` for animated kinds (e.g. `[("_2", frame2)]` for
    `sconce` / `torch` / `water`), empty otherwise. Terrain, side-view kinds and ``hud_portrait`` are
    synthesized natively at `size` (a 32x32 terrain doubles the feature scale instead of upscaling);
    fixed-layout props are drawn at their native size and scaled with nearest-neighbor.
    """
    palette_path = palette
    if kind not in TILE_KINDS:
        raise InputError(f"unknown tile kind '{kind}'; choose from {', '.join(TILE_KINDS)}", param="kind")
    size = check_size(size)
    if isinstance(variant, bool) or not isinstance(variant, (int, np.integer)) or variant < 0:
        raise InputError(f"variant must be a non-negative integer, got {variant!r}", param="variant")
    variant = int(variant)
    native_synth = kind in TERRAIN_KINDS or kind in SIDE_KINDS
    if native_synth:
        tsize = _native_terrain_size(kind, size)
        if min(tsize) < 8:
            raise InputError(f"{kind} needs a size of at least 8x8, got {tsize[0]}x{tsize[1]}", param="size")

    extras: list[tuple[str, Image.Image]] = []
    if kind == "hud_portrait":
        if source is None:
            raise InputError("hud_portrait requires a source sprite (--source master.png)", param="source")
        im = make_hud_portrait(source, size or (14, 14), palette_path=palette_path)
    elif kind == "water":
        im = make_water(palette_path, 0, tsize, variant)
        extras.append(("_2", make_water(palette_path, 1, tsize, variant)))
    elif kind in _TERRAIN_MAKERS:
        im = _TERRAIN_MAKERS[kind](palette_path, tsize, variant)
    elif kind in _SIDE_MAKERS:
        im = _SIDE_MAKERS[kind](palette_path, tsize, variant)
    elif kind == "stair_up":
        im = make_stair(palette_path, True)
    elif kind == "stair_down":
        im = make_stair(palette_path, False)
    elif kind == "sconce":
        im = make_sconce(palette_path, 0)
        extras.append(("_2", make_sconce(palette_path, 1)))
    elif kind == "torch":
        im = make_torch(palette_path, 0)
        extras.append(("_2", make_torch(palette_path, 1)))
    elif kind == "whip":
        im = make_whip(False, palette_path)
    elif kind == "whip_power":
        im = make_whip(True, palette_path)
    else:
        im = _PROP_MAKERS[kind](palette_path)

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
        "seamless": SEAMLESS_AXES.get(kind, ""),
        "view": "side" if kind in SIDE_KINDS else "top" if kind in TERRAIN_KINDS else "prop",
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
) -> dict:
    """Generate a tile/prop and write it to `out_path` (plus `<stem>_2.png` for animated kinds).

    With ``variants=N`` (terrain and side-view kinds) N interchangeable variants `variant` ..
    `variant + N - 1` are written: the first to `out_path`, the others to `<stem>_v1.png` ..
    `<stem>_v{N-1}.png` (animated frames of variant k to `<stem>_v{k}_2.png`).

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
        im, extras, meta_k = generate_tile_image(kind, palette_path, size, src_image, variant + k)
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
    }
