"""mode8.fx: Deterministic, palette-locked VFX frame kit.

Sprite-derived effects (need a master sprite, reuse only its colors / the locked palette):
  hitflash, dissolve, spawn, shatter, afterimage, outline_pulse.
Standalone effects (drawn from scratch, shape-first, 8 keyed frames with per-frame timing):
  impact, slash_arc, explosion, smoke_puff, sparkle, dust_puff, heal, pickup.

Standalone effects are drawn the way a pixel VFX artist keys them: a short anticipation frame, the
burst, then a dissipation that removes mass by shrinking, splitting and rising (never by dithering or
by hollowing a disc into a ring). Shapes are built from clean pixel circles, tapered wedges and swept
crescents; each effect is shaded on named material ramps of the palette (:mod:`mode8.ramps`:
`flame`, `neutral`, `ice`, `gold`, `sand`, `foliage`), and its 1 px contour is, by default, the
darkest tone of the ramp it surrounds (``outline="ramp"``; ``"black"`` forces `#000000`, ``"none"``
drops it). Every frame keeps its own duration (``meta["animation"]["durations"]``, ms).

Every frame has binary alpha ({0, 255}), never introduces off-palette colors, contains no checker
dither and no isolated single pixels, so it passes :func:`mode8.lint.lint_image` against the palette.
"""
from __future__ import annotations

import json
import math
import os
import re

import numpy as np
from PIL import Image

from .errors import InputError, as_int, require_file, validate_output_name
from .limits import MAX_FX_FRAMES, MAX_FX_SIDE
from .lint import components
from .pixelize import nearest_palette, palette_colors, resolve_palette, srgb_to_oklab
from .recolor import _hue_dist, _lch, _ramp_hue, _ramp_is_neutral, ramp_groups
from .sheet import render_contact_sheet

SPRITE_FX_KINDS = ("hitflash", "dissolve", "spawn", "shatter", "afterimage", "outline_pulse")
STANDALONE_FX_KINDS = ("impact", "slash_arc", "explosion", "smoke_puff", "sparkle", "dust_puff", "heal", "pickup")
FX_KINDS = SPRITE_FX_KINDS + STANDALONE_FX_KINDS

FX_DEFAULT_SIZES: dict[str, tuple[int, int]] = {
    "impact": (24, 24),
    "slash_arc": (32, 32),
    "explosion": (32, 32),
    "smoke_puff": (24, 24),
    "sparkle": (16, 16),
    "dust_puff": (32, 16),
    "heal": (24, 32),
    "pickup": (24, 24),
}
FX_LOOPS = {"afterimage", "outline_pulse", "sparkle"}
FX_MAX_FRAMES = MAX_FX_FRAMES  # mode8.limits
FX_MAX_SIDE = MAX_FX_SIDE
FX_OUTLINES = ("ramp", "black", "none")
FX_STANDALONE_FRAMES = 8   # standalone effects are keyed on 8 frames
FX_SPRITE_FRAMES = 6
_PREFIX_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
FX_FPS = 12
FX_TIMING_SUFFIX = ".anim.json"   # the `mode8 anim` timing sidecar format (schema mode8.anim/1)

# Per-frame durations (ms) of the 8 keyed frames: quick anticipation and burst, longer dissipation.
FX_DURATIONS: dict[str, tuple[int, ...]] = {
    "impact": (30, 40, 50, 60, 60, 70, 70, 80),
    "slash_arc": (30, 30, 40, 50, 50, 60, 60, 70),
    "explosion": (40, 50, 60, 70, 80, 90, 100, 120),
    "smoke_puff": (60, 70, 80, 90, 100, 110, 120, 130),
    "sparkle": (100, 70, 60, 130, 60, 70, 80, 180),
    "dust_puff": (50, 60, 70, 80, 80, 90, 100, 110),
    "heal": (90, 80, 80, 80, 80, 80, 90, 110),
    "pickup": (40, 50, 60, 60, 70, 70, 80, 100),
}

RGB = tuple[int, int, int]
BLACK: RGB = (0, 0, 0)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _t(i: int, n: int) -> float:
    return i / (n - 1) if n > 1 else 0.0


def _ease_out(t: float) -> float:
    t = min(1.0, max(0.0, t))
    return 1.0 - (1.0 - t) ** 2


def _clamp01(v: float) -> float:
    return min(1.0, max(0.0, v))


def _lum(c: RGB) -> float:
    return float(srgb_to_oklab(np.array(c, dtype=float))[0])


def _palette_cols(palette_path) -> list[RGB] | None:
    if palette_path is None:
        return None
    cols = [tuple(int(v) for v in row) for row in palette_colors(palette_path)]
    usable = [c for c in dict.fromkeys(cols) if c != BLACK]
    if not usable:
        raise InputError(f"palette {palette_path} has no non-black colors to draw effects with", param="palette")
    return sorted(usable, key=lambda c: (_lum(c), c))


def _sprite_cols(arr: np.ndarray) -> list[RGB]:
    px = arr[..., :3][arr[..., 3] >= 128]
    if not len(px):
        return []
    cols = [tuple(int(v) for v in c) for c in np.unique(px.reshape(-1, 3), axis=0)]
    return sorted((c for c in cols if c != BLACK), key=lambda c: (_lum(c), c))


def _nearest(colors: list[RGB], targets: np.ndarray) -> np.ndarray:
    return nearest_palette(np.asarray(targets, dtype=float).reshape(-1, 3), np.array(colors, dtype=np.uint8), "oklab")


def _drop_specks(mask: np.ndarray) -> np.ndarray:
    """Remove 8-connected islands of <= 2 px, always keeping the largest component."""
    h, w = mask.shape
    if not mask.any():
        return mask
    comps = sorted(components(mask.tolist(), w, h), key=len, reverse=True)
    out = mask.copy()
    for comp in comps[1:]:
        if len(comp) <= 2:
            xs, ys = zip(*comp)
            out[list(ys), list(xs)] = False
    return out


def _neighbors4(mask: np.ndarray) -> np.ndarray:
    p = np.pad(mask, 1, constant_values=False)
    return p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]


def _touches_bg8(opaque: np.ndarray) -> np.ndarray:
    p = np.pad(~opaque, 1, constant_values=True)
    return (p[:-2, :-2] | p[:-2, 1:-1] | p[:-2, 2:] | p[1:-1, :-2] | p[1:-1, 2:]
            | p[2:, :-2] | p[2:, 1:-1] | p[2:, 2:])


def _finish(arr: np.ndarray) -> Image.Image:
    """Binarize alpha, clear transparent RGB and drop specks."""
    out = arr.copy()
    keep = _drop_specks(out[..., 3] >= 128)
    out[..., 3] = np.where(keep, 255, 0).astype(np.uint8)
    out[~keep] = 0
    return Image.fromarray(out, "RGBA")


def _value_noise(h: int, w: int, cell: float, rng: np.random.Generator) -> np.ndarray:
    """Smooth value noise in [0, 1] (bilinear over a random lattice with smoothstep weights)."""
    gh, gw = int(math.ceil(h / cell)) + 2, int(math.ceil(w / cell)) + 2
    lat = rng.random((gh, gw))
    yy, xx = np.mgrid[0:h, 0:w].astype(float)
    fy, fx = (yy + 0.5) / cell, (xx + 0.5) / cell
    y0, x0 = np.floor(fy).astype(int), np.floor(fx).astype(int)
    ty, tx = fy - y0, fx - x0
    ty, tx = ty * ty * (3 - 2 * ty), tx * tx * (3 - 2 * tx)
    a, b = lat[y0, x0], lat[y0, x0 + 1]
    c, d = lat[y0 + 1, x0], lat[y0 + 1, x0 + 1]
    return (a * (1 - tx) + b * tx) * (1 - ty) + (c * (1 - tx) + d * tx) * ty


# ---------------------------------------------------------------------------
# Sprite-derived effects
# ---------------------------------------------------------------------------

def _pool(arr: np.ndarray, pal_cols: list[RGB] | None) -> list[RGB]:
    pool = pal_cols or _sprite_cols(arr)
    if not pool:
        raise InputError("source sprite has no non-black opaque colors (and no palette was given)", param="source")
    return pool


def _accent_ramp(pool: list[RGB]) -> list[RGB]:
    ramps = ramp_groups(pool) or [pool]
    return max(ramps, key=lambda r: (float(_lch(r)[1].max()), _lum(r[-1]), len(r)))


def _cool_ramp(pool: list[RGB]) -> list[RGB]:
    ramps = ramp_groups(pool) or [pool]
    chrom = [r for r in ramps if not _ramp_is_neutral(r)]
    if not chrom:
        return max(ramps, key=len)
    return min(chrom, key=lambda r: (_hue_dist(_ramp_hue(r), 235.0), -len(r)))


def _fx_hitflash(arr: np.ndarray, pool: list[RGB], n: int) -> list[Image.Image]:
    bright = pool[-1]
    op = arr[..., 3] >= 128
    body = op & ~(arr[..., :3] == 0).all(axis=-1)
    uniq = _sprite_cols(arr)
    frames = []
    for i in range(n):
        out = arr.copy()
        if i % 2 == 0 and i < n - 1:
            out[body, :3] = bright
        else:
            e = (1.0 - _t(i, n)) ** 2 * 0.65
            if e > 0 and uniq:
                src = np.array(uniq, dtype=float)
                tinted = _nearest(pool, src + (np.array(bright, dtype=float) - src) * e)
                orig = arr[..., :3]
                for c, tc in zip(uniq, tinted):  # match against the untouched source: no chained remaps
                    out[body & (orig == c).all(axis=-1), :3] = tc
        frames.append(_finish(out))
    return frames


def _dissolve_frames(arr: np.ndarray, pool: list[RGB], n: int, seed: int = 0) -> list[Image.Image]:
    """Burn-away dissolve: the sprite erodes in smooth noise clusters behind a glowing ember front.

    No ordered dither: the eroded region is a threshold of smooth value noise (blobs a few pixels wide)
    ranked over the opaque pixels, so frame i removes a fixed share and the counts fall monotonically.
    """
    h, w = arr.shape[:2]
    bright = pool[-1]
    op = arr[..., 3] >= 128
    rng = np.random.default_rng(1009 + int(seed))
    cell = max(2.0, min(h, w) / 7.0)
    field = 0.75 * _value_noise(h, w, cell, rng) + 0.25 * _value_noise(h, w, cell / 2.0, rng)
    field = field + 0.12 * (np.mgrid[0:h, 0:w][0] / max(1, h - 1))   # burns slightly from the top
    vals = field[op]
    rank = np.zeros((h, w), dtype=float)
    if len(vals):
        order = np.argsort(np.argsort(vals, kind="stable"), kind="stable")
        rank[op] = (order + 0.5) / len(vals)
    frames = []
    for i in range(n):
        p = _t(i, n) * 0.92
        out = arr.copy()
        if i > 0:
            gone = op & (rank < p)
            out[gone] = 0
            ember = op & (rank >= p) & (rank < p + 0.07)
            out[ember, :3] = bright
        frames.append(_finish(out))
    return frames


def _fx_shatter(arr: np.ndarray, pool: list[RGB], n: int, seed: int) -> list[Image.Image]:
    h, w = arr.shape[:2]
    rng = np.random.default_rng(seed)
    op = arr[..., 3] >= 128
    ys, xs = np.nonzero(op)
    if not len(ys):
        raise InputError("source sprite is empty", param="source")
    cy, cx = ys.mean() + 0.5, xs.mean() + 0.5
    cell = 2 if max(h, w) <= 48 else 3
    chunks = []
    for by in range(0, h, cell):
        for bx in range(0, w, cell):
            m = op[by:by + cell, bx:bx + cell]
            if not m.any():
                continue
            ccy, ccx = by + cell / 2.0, bx + cell / 2.0
            ang = math.atan2(ccy - cy, ccx - cx) + float(rng.uniform(-0.45, 0.45))
            spd = float(rng.uniform(0.55, 1.0)) * 0.42 * max(h, w)
            life = float(rng.uniform(0.55, 1.15))
            chunks.append((by, bx, arr[by:by + cell, bx:bx + cell].copy(), ang, spd, life))
    frames = []
    for i in range(n):
        t = _t(i, n)
        out = np.zeros_like(arr)
        for by, bx, block, ang, spd, life in chunks:
            if i > 0 and t > life:
                continue
            d = spd * t
            oy = by + int(round(math.sin(ang) * d + 0.25 * max(h, w) * t * t))
            ox = bx + int(round(math.cos(ang) * d))
            bh, bw = block.shape[:2]
            for yy in range(bh):
                for xx in range(bw):
                    if block[yy, xx, 3] >= 128:
                        ty, tx = oy + yy, ox + xx
                        if 0 <= ty < h and 0 <= tx < w:
                            out[ty, tx] = block[yy, xx]
        frames.append(_finish(out))
    return frames


def _fx_afterimage(arr: np.ndarray, pool: list[RGB], n: int) -> list[Image.Image]:
    h, w = arr.shape[:2]
    ramp = _cool_ramp(pool)
    near = ramp[min(len(ramp) - 1, (2 * len(ramp)) // 3)]
    far = ramp[max(0, (len(ramp) - 1) // 3)]
    op = arr[..., 3] >= 128
    frames = []
    for i in range(n):
        out = np.zeros_like(arr)
        ghosts = [(2, far), (1, near)] if i % 2 == 0 else [(1, far)]
        for dx, col in ghosts:  # trail behind a right-moving sprite (to the left), far ghost first
            shifted = np.zeros_like(op)
            shifted[:, : w - dx] = op[:, dx:]
            out[shifted, :3] = col
            out[shifted, 3] = 255
        out[op] = arr[op]
        frames.append(_finish(out))
    return frames


def _fx_outline_pulse(arr: np.ndarray, pool: list[RGB], n: int) -> list[Image.Image]:
    op = arr[..., 3] >= 128
    black = op & (arr[..., :3] == 0).all(axis=-1)
    outline = black & _touches_bg8(op)
    base = arr.copy()
    if not outline.any():  # no inked outline yet: pulse a fresh 1px ring around the silhouette
        outline = _neighbors4(op) & ~op
        base[outline] = (0, 0, 0, 255)
    seq = [BLACK] + list(_accent_ramp(pool))
    frames = []
    for i in range(n):
        s = (1.0 - math.cos(2.0 * math.pi * i / n)) / 2.0 if n > 1 else 0.0
        col = seq[int(round(s * (len(seq) - 1)))]
        out = base.copy()
        out[outline, :3] = col
        frames.append(_finish(out))
    return frames


# ---------------------------------------------------------------------------
# Standalone effects: tones
# ---------------------------------------------------------------------------

# Tone groups per effect: (group, material, hot end, contour level). A group is the material's 5-tone
# ramp, extended one step darker and, with `hot`, one step lighter (a white-hot core / glint); the
# "ramp" contour uses the group's `contour level` (0 = its darkest tone; soft light materials such as a
# white smoke puff use a step above it so the edge stays dark but not inked).
_FX_GROUPS: dict[str, tuple[tuple[str, str, bool, int], ...]] = {
    "explosion": (("fire", "flame", True, 0), ("smoke", "neutral", False, 0)),
    "impact": (("fire", "flame", True, 0),),
    "slash_arc": (("edge", "ice", True, 0),),
    "smoke_puff": (("smoke", "neutral", False, 1),),
    "sparkle": (("glow", "gold", True, 0),),
    "dust_puff": (("dust", "sand", False, 1),),
    "heal": (("glow", "foliage", True, 0),),
    "pickup": (("glow", "gold", True, 0),),
}

_M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929],
                [0.2119034982, 0.6806995451, 0.1073969566],
                [0.0883024619, 0.2817188376, 0.6299787005]])
_M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468],
                [1.9779984951, -2.4285922050, 0.4505937099],
                [0.0259040371, 0.7827717662, -0.8086757660]])


def _oklch_to_rgb(L: float, C: float, h_deg: float) -> RGB:
    a, b = C * math.cos(math.radians(h_deg)), C * math.sin(math.radians(h_deg))
    lms = np.linalg.solve(_M2, np.array([L, a, b])) ** 3
    lin = np.clip(np.linalg.solve(_M1, lms), 0.0, 1.0)
    srgb = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * lin ** (1 / 2.4) - 0.055)
    return tuple(int(round(float(v) * 255)) for v in np.clip(srgb, 0, 1))  # type: ignore[return-value]


def _lch1(c: RGB) -> tuple[float, float, float]:
    from .ramps import oklch

    v = oklch(np.array(c, dtype=float))
    return float(v[0]), float(v[1]), float(v[2])


def _group_tones(palette, material: str, hot: bool) -> list[RGB]:
    """Dark -> light tones of one effect group: contour step, the material ramp, optional hot step."""
    from .ramps import ramp

    base = [c for c in dict.fromkeys(tuple(int(v) for v in c) for c in ramp(palette, material, n=5)) if c != BLACK]
    l0, c0, h0 = _lch1(base[0])
    lt, ct, ht = _lch1(base[-1])
    if palette is None:
        dark = _oklch_to_rgb(max(0.12, l0 - 0.15), c0 * 0.8, h0 - 8.0)
        tones = [dark] + base
        if hot:
            tones.append(_oklch_to_rgb(min(0.985, lt + 0.06), ct * 0.35, ht + 6.0))
        return tones
    cols = [c for c in (_palette_cols(palette) or []) if c not in base]
    lch = {c: _lch1(c) for c in cols}
    darker = [c for c in cols if l0 - 0.45 < lch[c][0] < l0 - 0.05]
    if darker:
        def dscore(c: RGB) -> float:
            L, C, H = lch[c]
            return abs(L - (l0 - 0.17)) + _hue_dist(H, h0) / 180.0 * min(C, max(c0, 0.02)) * 4.0 + 0.3 * max(0.0, C - c0)
        base = [min(darker, key=lambda c: (round(dscore(c), 6), c))] + base
    if hot:
        lighter = [c for c in cols if lch[c][0] > lt + 0.025 and (lch[c][1] < 0.09 or _hue_dist(lch[c][2], ht) < 60)]
        if lighter:
            base.append(max(lighter, key=lambda c: (lch[c][0], c)))
    return base


class _Tones:
    """Role ids (1-based) of every (group, design level) of one effect, mapped onto the palette.

    Design levels come from the default palette (contour, ramp, hot step); a palette with fewer or
    repeated tones maps them by rank, so a level always exists and lightness order is kept."""

    def __init__(self, kind: str, palette) -> None:
        self.colors: list[RGB] = [BLACK]
        self.group_of: list[str | None] = [None]
        self.levels: dict[str, list[int]] = {}
        self.contour_level: dict[str, int] = {}
        for gname, material, hot, contour in _FX_GROUPS[kind]:
            self.contour_level[gname] = contour
            design = _group_tones(None, material, hot)
            tones = design if palette is None else _group_tones(palette, material, hot)
            n, m = len(design), len(tones)
            ids = []
            for lv in range(n):
                k = int(round(lv * (m - 1) / (n - 1))) if n > 1 else m - 1
                self.colors.append(tones[k])
                self.group_of.append(gname)
                ids.append(len(self.colors) - 1)
            self.levels[gname] = ids

    def r(self, group: str, level: int) -> int:
        ids = self.levels[group]
        return ids[max(0, min(len(ids) - 1, int(level)))]

    def top(self, group: str) -> int:
        return len(self.levels[group]) - 1

    def contour(self, role: int) -> int:
        g = self.group_of[role]
        return self.levels[g][self.contour_level[g]] if g is not None else 0


# ---------------------------------------------------------------------------
# Standalone effects: drawing primitives (role-id canvas)
# ---------------------------------------------------------------------------

class _Cv:
    def __init__(self, w: int, h: int) -> None:
        self.w, self.h = w, h
        yy, xx = np.mgrid[0:h, 0:w]
        self.X = xx.astype(float) + 0.5
        self.Y = yy.astype(float) + 0.5
        self.role = np.zeros((h, w), dtype=np.int16)
        self.S = float(min(w, h))

    def empty(self) -> np.ndarray:
        return np.zeros((self.h, self.w), dtype=bool)

    @staticmethod
    def _snap(c: float, d: int) -> float:
        return math.floor(c) + 0.5 if d % 2 else float(round(c))

    def disc(self, cx: float, cy: float, r: float) -> np.ndarray:
        """A clean pixel circle of diameter round(2r): centred on a pixel (odd) or a corner (even)."""
        d = int(round(2.0 * r))
        if d <= 0:
            return self.empty()
        cx, cy = self._snap(cx, d), self._snap(cy, d)
        rr = (d / 2.0) ** 2
        m = (self.X - cx) ** 2 + (self.Y - cy) ** 2 <= rr + 1e-9
        if d == 3:  # a 3 px circle is a plus, not a square
            m &= ~((np.abs(self.X - cx) > 0.9) & (np.abs(self.Y - cy) > 0.9))
        return m

    def ellipse(self, cx: float, cy: float, rx: float, ry: float) -> np.ndarray:
        dx, dy = int(round(2.0 * rx)), int(round(2.0 * ry))
        if dx <= 0 or dy <= 0:
            return self.empty()
        cx, cy = self._snap(cx, dx), self._snap(cy, dy)
        return ((self.X - cx) / (dx / 2.0)) ** 2 + ((self.Y - cy) / (dy / 2.0)) ** 2 <= 1.0 + 1e-9

    def wedge(self, x0: float, y0: float, x1: float, y1: float, w0: float, w1: float) -> tuple[np.ndarray, np.ndarray]:
        """A tapered stroke from (x0, y0) (width w0) to (x1, y1) (width w1); also returns u (0..1 along it)."""
        vx, vy = x1 - x0, y1 - y0
        L2 = vx * vx + vy * vy
        if L2 < 1e-9:
            return self.disc(x0, y0, w0 / 2.0), np.zeros((self.h, self.w))
        u = np.clip(((self.X - x0) * vx + (self.Y - y0) * vy) / L2, 0.0, 1.0)
        dist = np.hypot(self.X - (x0 + u * vx), self.Y - (y0 + u * vy))
        half = np.maximum(0.5, (w0 + (w1 - w0) * u) / 2.0)
        return dist <= half, u

    def ray(self, cx: int, cy: int, dx: int, dy: int, length: int) -> list[tuple[int, int]]:
        """Pixels of a 1 px axis or 45-degree ray starting next to (cx, cy)."""
        out = []
        for s in range(1, length + 1):
            x, y = cx + dx * s, cy + dy * s
            if 0 <= x < self.w and 0 <= y < self.h:
                out.append((x, y))
        return out

    def put(self, mask: np.ndarray, role: int) -> None:
        self.role[mask] = role


def _shift(mask: np.ndarray, dx: int, dy: int) -> np.ndarray:
    """`mask` moved by (dx, dy), empty where it moved in from outside."""
    h, w = mask.shape
    out = np.zeros_like(mask)
    ys, yd = (slice(0, h - dy), slice(dy, h)) if dy >= 0 else (slice(-dy, h), slice(0, h + dy))
    xs, xd = (slice(0, w - dx), slice(dx, w)) if dx >= 0 else (slice(-dx, w), slice(0, w + dx))
    out[yd, xd] = mask[ys, xs]
    return out


def _erode4(mask: np.ndarray) -> np.ndarray:
    p = np.pad(mask, 1, constant_values=False)
    return mask & p[:-2, 1:-1] & p[2:, 1:-1] & p[1:-1, :-2] & p[1:-1, 2:]


def _lit_lobes(cv: _Cv, T: _Tones, group: str, lobes, levels=(1, 2, 3, 4), crease: bool = True) -> np.ndarray:
    """Paint a cluster of lobes as one cloud lit from the top-left: lobes are filled back to front in
    the mid tone, each big lobe gets a rounded highlight cap toward the light (covered again by any lobe
    in front of it, so the caps describe the lobes), and the cloud's own lower-right silhouette gets a
    shadow band. With `crease`, a front lobe's upper-left edge darkens one step where it overlaps the
    lobe behind it, separating the puffs without outlining them. `lobes` = [(cx, cy, rx, ry)]; lobes
    under 4 px across are skipped. Returns the union mask."""
    shadow, mid, light, hi = levels
    union = cv.empty()
    crease_px = cv.empty()
    sizes = []
    for cx, cy, rx, ry in lobes:
        if rx < 2.0 or ry < 2.0:
            continue
        m = cv.ellipse(cx, cy, rx, ry) if abs(rx - ry) > 1e-6 else cv.disc(cx, cy, rx)
        if not m.any():
            continue
        if crease and union.any() and min(rx, ry) >= 2.5:
            edge = m & ~_erode4(m) & _shift(union, 1, 1) & ((cv.X - cx) / rx + (cv.Y - cy) / ry < -0.2)
            crease_px |= edge
        crease_px &= ~(m & _erode4(m))
        cv.role[m] = T.r(group, mid)
        if min(rx, ry) >= 2.4:
            cap = cv.ellipse(cx - rx * 0.32, cy - ry * 0.36, max(1.0, rx * 0.5), max(1.0, ry * 0.42)) & m & _erode4(m)
            cv.role[cap] = T.r(group, light)
            if hi is not None and hi != light and min(rx, ry) >= 3.6:
                glint = cv.disc(cx - rx * 0.42, cy - ry * 0.46, 1.0) & cap
                cv.role[glint] = T.r(group, hi)
        union |= m
        sizes.append(min(rx, ry))
    if not union.any():
        return union
    k = 2 if max(sizes) >= 4.5 else 1
    shade = union & ~_shift(union, -k, -k)
    cv.role[shade] = T.r(group, shadow)
    if crease:
        cv.role[crease_px & union & ~shade] = T.r(group, max(shadow, mid - 1))
    return union


# ---------------------------------------------------------------------------
# Standalone effects: the eight effects (each: params(w, h, rng) -> p, draw(cv, T, t, p))
# ---------------------------------------------------------------------------

def _explosion_params(w: int, h: int, rng: np.random.Generator) -> dict:
    k = 6
    base = float(rng.uniform(0, 2 * math.pi))
    # (angle, distance factor, radius factor, extra heat time, rise factor); the centre blob first
    blobs = [(-math.pi / 2, 0.15, 1.12, 0.16, 1.15)]
    for j in range(k):
        a = base + 2 * math.pi * j / k + float(rng.uniform(-0.3, 0.3))
        low = math.sin(a) > 0.2           # lower blobs keep their fire longer, upper ones turn to smoke first
        blobs.append((a, float(rng.uniform(0.75, 1.0)), float(rng.uniform(0.74, 0.92)),
                      (0.0 if low else -0.06) + float(rng.uniform(-0.02, 0.02)),
                      float(rng.uniform(0.75, 1.0)) * (0.8 if low else 1.15)))
    return {"blobs": blobs, "noise": _value_noise(h, w, max(4.0, min(w, h) / 4.0), rng)}


def _explosion(cv: _Cv, T: _Tones, t: float, p: dict) -> None:
    S, w, h = cv.S, cv.w, cv.h
    cx, cy = w / 2.0, h / 2.0 + S * 0.1
    if t < 0.07:  # anticipation: a small white-hot pop with four stubby flares
        for j in range(4):
            ang = j * math.pi / 2
            m, _u = cv.wedge(cx, cy, cx + math.cos(ang) * S * 0.2, cy + math.sin(ang) * S * 0.2, 3.2, 1.0)
            cv.put(m, T.r("fire", 4))
        cv.put(cv.disc(cx, cy, S * 0.13), T.r("fire", 5))
        cv.put(cv.disc(cx, cy, S * 0.08), T.r("fire", 6))
        return
    env = (t / 0.3) ** 0.25 if t < 0.3 else 1.0 - 0.3 * ((t - 0.3) / 0.7) ** 1.1
    spread = S * 0.24 * _ease_out(t / 0.4)
    rise_t = max(0.0, (t - 0.3) / 0.7)
    lobes, fire = [], []
    for j, (a, dj, rj, hd, rise) in enumerate(p["blobs"]):
        # lower lobes are consumed first; the centre and the upper lobes rise on as the last puffs
        low = math.sin(a) > 0.2 and j
        start = 0.42 + 0.05 * (j % 2) if low else 0.7 + 0.06 * (j % 3)
        fade = 1.0 if j == 0 else max(0.0, 1.0 - max(0.0, t - start) / (0.32 if low else 0.45))
        if j and fade <= 0.0:
            continue
        r = S * 0.19 * rj * env * (0.45 + 0.55 * fade)
        bx = cx + math.cos(a) * spread * dj * (1.0 + 0.2 * rise_t)
        by = cy + math.sin(a) * spread * dj * 0.8 - S * 0.34 * rise * rise_t ** 1.2
        by = max(by, r + 2.0)          # smoke rises up to the top of the canvas, never through it
        heat = _clamp01(1.0 - (t - 0.22 - hd) / 0.32)
        if r < 2.2:
            continue
        lobes.append((bx, by, r, r))
        fire.append((bx, by, r, heat))
    lobes.sort(key=lambda b: b[1])
    union = _lit_lobes(cv, T, "smoke", lobes, levels=(2, 3, 4, 5))
    if t > 0.5:  # the smoke column thins from below as it rises
        g = ((t - 0.5) / 0.5) ** 0.8
        col_y = cy - S * 0.3 * rise_t ** 1.2
        for bx, by, br in ((-0.12, 0.44, 0.3), (0.18, 0.4, 0.26)):
            cut = cv.disc(cx + bx * S, col_y + by * S, S * br * g)
            cv.role[cut] = 0
            union &= ~cut
    # the fire: a heat field over the lobes; cooling shrinks each lobe's fire toward its core (embers
    # stay bright and small) instead of darkening it into a red patch
    v = np.zeros((cv.h, cv.w))
    for bx, by, r, heat in fire:
        if heat <= 0.05:
            continue
        rf = r * (0.35 + 0.65 * heat ** 0.8)
        d = np.hypot(cv.X - bx, cv.Y - by) / max(rf, 0.5)
        peak = 0.5 + 0.5 * heat
        v = np.maximum(v, np.where(d <= 1.0, peak * (0.3 + 0.7 * np.clip(1.0 - d, 0.0, 1.0) ** 0.8), 0.0))
    v = np.where(union, v + (p["noise"] - 0.5) * 0.12 * (1.0 - v), 0.0)
    for thr, lv in ((0.2, 1), (0.32, 2), (0.45, 3), (0.58, 4), (0.71, 5), (0.84, 6)):
        cv.role[union & (v >= thr)] = T.r("fire", lv)


def _bite(cv: _Cv, bites, t0: float, t: float, S: float, cx: float, cy: float) -> None:
    """Dissipation by bites: transparent circles that move in from outside the cloud (from below and
    the sides) and eat it into scalloped, thinning wisps. `bites` = [(angle deg, start dist, end dist,
    radius)] in canvas units around (cx, cy); nothing before `t0`."""
    if t <= t0:
        return
    g = (t - t0) / (1.0 - t0)
    for ang, d0, d1, r in bites:
        d = d0 + (d1 - d0) * _ease_out(g)
        rr = S * r * min(1.0, 0.45 + 0.8 * g)
        x = cx + math.cos(math.radians(ang)) * d * S
        y = cy + math.sin(math.radians(ang)) * d * S
        cv.role[cv.disc(x, y, rr)] = 0


def _smoke_params(w: int, h: int, rng: np.random.Generator) -> dict:
    j = lambda s: float(rng.uniform(-s, s))  # noqa: E731
    lobes = [  # (dx, dy, r) in canvas units; back lobes first
        (-0.09 + j(0.02), -0.13 + j(0.02), 0.14),
        (0.11 + j(0.02), -0.12 + j(0.02), 0.13),
        (-0.19 + j(0.02), 0.04 + j(0.01), 0.13),
        (0.19 + j(0.02), 0.03 + j(0.01), 0.135),
        (0.0 + j(0.02), 0.03, 0.18),
    ]
    bites = [(a + j(8.0), 0.52, d1, r) for a, d1, r in
             ((100.0, 0.2, 0.2), (55.0, 0.24, 0.19), (145.0, 0.24, 0.19), (12.0, 0.3, 0.17), (172.0, 0.3, 0.17),
              (-35.0, 0.36, 0.14))]
    return {"lobes": lobes, "bites": bites}


def _smoke_puff(cv: _Cv, T: _Tones, t: float, p: dict) -> None:
    S, w, h = cv.S, cv.w, cv.h
    cx = w / 2.0
    cy = h * 0.66 - h * 0.26 * _ease_out(t)
    grow = 0.68 + 0.32 * _ease_out(t / 0.28) if t < 0.28 else 1.0 - 0.15 * (t - 0.28) / 0.72
    if t < 0.1:  # anticipation: a tight little puff low down
        lobes = [(cx - S * 0.12, cy + S * 0.06, S * 0.1, S * 0.1), (cx + S * 0.12, cy + S * 0.06, S * 0.1, S * 0.1),
                 (cx, cy, S * 0.13, S * 0.13)]
        _lit_lobes(cv, T, "smoke", lobes, levels=(3, 4, 5, 5))
        return
    spread = 1.0 + 0.2 * t
    lobes = []
    for dx, dy, r in p["lobes"]:
        rr = max(2.1, S * r * grow)
        lobes.append((cx + dx * S * spread, cy + dy * S * spread, rr, rr))
    _lit_lobes(cv, T, "smoke", lobes, levels=(3, 4, 5, 5))
    _bite(cv, p["bites"], 0.3, t, S, cx, cy)


def _dust_params(w: int, h: int, rng: np.random.Generator) -> dict:
    side = []
    for s in (-1, 1):
        # (offset behind the leading puff, radius, vanish time, rise) per puff, leading puff first
        for k, (off, r, vanish) in enumerate(((0.0, 0.23, 1.15), (0.17, 0.19, 0.9), (0.3, 0.15, 0.7))):
            side.append((s, off + float(rng.uniform(-0.01, 0.01)), r * float(rng.uniform(0.95, 1.05)),
                         vanish + float(rng.uniform(-0.03, 0.03)), k))
    return {"lobes": side}


def _dust_puff(cv: _Cv, T: _Tones, t: float, p: dict) -> None:
    w, h = cv.w, cv.h
    S = float(h)
    ground = h - 2.0
    lobes = []
    if t < 0.1:  # anticipation: a low squashed puff where the foot hit
        lobes += [(w / 2.0 - S * 0.2, ground - S * 0.17, S * 0.22, S * 0.17),
                  (w / 2.0 + S * 0.2, ground - S * 0.17, S * 0.22, S * 0.17),
                  (w / 2.0, ground - S * 0.22, S * 0.26, S * 0.22)]
    else:
        lead = w * (0.1 + 0.24 * _ease_out((t - 0.05) / 0.75))
        for s, off, r, vanish, k in sorted(p["lobes"], key=lambda q: -q[4]):
            life = max(0.0, 1.0 - max(0.0, t - 0.3) / max(0.05, vanish - 0.3))
            if life <= 0.0:
                continue
            rr = S * r * (0.55 + 0.45 * life) * (1.0 if t > 0.2 else 0.85)
            x = w / 2.0 + s * max(0.0, lead - off * w * (0.6 + 0.4 * t))
            x = min(max(x, rr * 1.05 + 1.5), w - rr * 1.05 - 1.5)
            y = ground - rr - S * 0.28 * t * (1.0 + 0.4 * k)
            lobes.append((x, y, rr * 1.05, rr))
        if t < 0.35:
            c = S * 0.26 * (1.0 - t / 0.35)
            lobes.append((w / 2.0, ground - c, c * 1.2, c))
    _lit_lobes(cv, T, "dust", lobes, levels=(3, 4, 5, 5))


def _impact_params(w: int, h: int, rng: np.random.Generator) -> dict:
    k = 8
    base = float(rng.uniform(-0.15, 0.15))
    spikes = []
    for j in range(k):
        a = base + 2 * math.pi * j / k + float(rng.uniform(-0.12, 0.12))
        long = j % 2 == 0
        spikes.append((a, (float(rng.uniform(0.9, 1.0)) if long else float(rng.uniform(0.55, 0.68))), long))
    return {"spikes": spikes}


def _impact(cv: _Cv, T: _Tones, t: float, p: dict) -> None:
    S = cv.S
    cx, cy = cv.w / 2.0, cv.h / 2.0
    L = S * 0.40      # the longest spike; break-up streaks travel at most 12% further, inside the canvas
    if t < 0.07:  # anticipation: a tight four-point pop
        for j in range(4):
            a = j * math.pi / 2
            m, _u = cv.wedge(cx, cy, cx + math.cos(a) * S * 0.2, cy + math.sin(a) * S * 0.2, 2.6, 0.8)
            cv.put(m, T.r("fire", 5))
        cv.put(cv.disc(cx, cy, S * 0.1), T.r("fire", 6))
        return
    if t < 0.36:  # burst: a filled star of tapered spikes around a white-hot core
        g = _ease_out((t - 0.04) / 0.28)
        for a, ln, long in p["spikes"]:
            length = L * ln * (0.66 + 0.34 * g)
            m, u = cv.wedge(cx, cy, cx + math.cos(a) * length, cy + math.sin(a) * length, 4.4 - 1.2 * g, 0.8)
            cv.role[m & (u > 0.6)] = T.r("fire", 4 if g < 0.7 else 3)
            cv.role[m & (u <= 0.6)] = T.r("fire", 5)
        cv.put(cv.disc(cx, cy, S * (0.15 - 0.05 * g)), T.r("fire", 6))
        return
    # break-up: each spike detaches from the centre and flies out as a cooling streak that shortens
    u0 = (t - 0.36) / 0.64
    for j, (a, ln, long) in enumerate(p["spikes"]):
        if not long and u0 > 0.4:
            continue
        if long and u0 > (0.75, 0.9, 1.01, 0.82)[(j // 2) % 4]:
            continue      # the last streaks wink out one by one
        r1 = L * ln * (1.0 + 0.14 * _ease_out(u0))
        r0 = max(S * 0.12, r1 - L * ln * (0.6 - 0.5 * u0))
        r0 = min(r0, r1 - 1.6)
        m, u = cv.wedge(cx + math.cos(a) * r0, cy + math.sin(a) * r0, cx + math.cos(a) * r1, cy + math.sin(a) * r1,
                        1.0, 2.2 - 1.0 * u0)
        head = 4 if u0 < 0.25 else (3 if u0 < 0.6 else 2)
        cv.role[m & (u > 0.5)] = T.r("fire", head)
        cv.role[m & (u <= 0.5)] = T.r("fire", max(1, head - 1))


def _slash_params(w: int, h: int, rng: np.random.Generator) -> dict:
    return {}


def _slash_arc(cv: _Cv, T: _Tones, t: float, p: dict) -> None:
    """A swept crescent: the outer edge is a clean circle, the inner edge bulges toward the leading end;
    thick and white-hot as it sweeps, then it thins from the inside and the tail retracts into the tip."""
    S = cv.S
    cx, cy = cv.w * 0.47, cv.h * 0.57
    R = S * 0.43
    T0, SPAN = math.radians(-165.0), math.radians(205.0)
    head = T0 + SPAN * (0.2 + 0.8 * _ease_out(t / 0.42))
    tail = T0 + SPAN * 0.86 * _clamp01((t - 0.18) / 0.82) ** 0.8
    thick = S * 0.27 * ((0.42 + 0.58 * _ease_out(t / 0.3)) if t < 0.3 else 1.0 - 0.7 * ((t - 0.3) / 0.7) ** 0.9)
    span = max(1e-3, head - tail)
    ang = np.arctan2(cv.Y - cy, cv.X - cx)
    rel = (ang - tail) % (2 * math.pi)
    u = np.where(rel <= span, rel / span, -1.0)           # 0 at the tail, 1 at the leading edge
    uu = np.clip(u, 0.0, 1.0)
    prof = thick * uu ** 1.25 * np.sqrt(np.clip((1.0 - uu) / 0.2, 0.0, 1.0))
    r = np.hypot(cv.X - cx, cv.Y - cy)
    band = (u >= 0) & (r <= R) & (r >= R - prof) & (prof >= 0.6)
    depth = np.where(band, (R - r) / np.maximum(prof, 1e-6), 0.0)    # 0 outer edge .. 1 inner edge
    top = T.top("edge")
    lvl = np.full(cv.role.shape, 3)
    lvl = np.where(depth > 0.6, 2, lvl)
    lvl = np.where((depth > 0.6) & (u > 0.5), 3, lvl)
    lvl = np.where(depth <= 0.34, np.where(u > 0.3, top, 4), lvl)
    lvl = np.where((u < 0.18) & (depth > 0.34), 2, lvl)
    cv.role[band] = np.array([T.r("edge", int(v)) for v in lvl[band]], dtype=np.int16)


def _ray_runs(n: int) -> list[int]:
    """Tone index (0 hot, 1 light, 2 mid) of each pixel of an n px ray: hot near the core, cooling to
    the tip, every run at least 2 px long so no tone is a lone pixel."""
    if n <= 0:
        return []
    if n <= 3:
        return [0] + [1] * (n - 1) if n > 1 else [0]
    if n <= 5:
        return [0, 0] + [1] * (n - 2)
    hot = max(2, int(round(n * 0.34)))
    light = max(2, int(round(n * 0.33)))
    return [0] * hot + [1] * light + [2] * max(0, n - hot - light)


def _star(cv: _Cv, T: _Tones, group: str, cx: int, cy: int, plus: int, diag: int, core: int) -> None:
    """A twinkle star: 1 px rays (axis `plus`, diagonal `diag` long) around a diamond core of radius
    `core`; rays run white-hot near the core and cool to the tips."""
    top = T.top(group)
    tones = (top, top - 2, top - 3)
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        for (x, y), k in zip(cv.ray(cx, cy, dx, dy, plus), _ray_runs(plus)):
            cv.role[y, x] = T.r(group, tones[k])
    for dx, dy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
        for (x, y), k in zip(cv.ray(cx, cy, dx, dy, diag), _ray_runs(diag)):
            cv.role[y, x] = T.r(group, tones[min(2, k + 1)])
    if core >= 1:
        d = np.abs(cv.X - (cx + 0.5)) + np.abs(cv.Y - (cy + 0.5))
        cv.role[d <= core + 0.01] = T.r(group, top)
    cv.role[cy, cx] = T.r(group, top)


def _sparkle_params(w: int, h: int, rng: np.random.Generator) -> dict:
    return {}


# keyed twinkle, (axis ray, diagonal ray, core) per frame of 8: it grows into a four-point star, then
# the light turns 45 degrees (the diagonal rays take over) as it shrinks; other counts sample the keys
_SPARKLE_KEYS = ((2, 0, 0), (4, 0, 1), (5, 1, 1), (6, 2, 2), (4, 2, 1), (2, 3, 1), (1, 3, 1), (0, 2, 1))


def _keyed(keys, t: float) -> tuple[int, ...]:
    k = t * (len(keys) - 1)
    i0 = int(math.floor(k + 1e-9))
    i1 = min(len(keys) - 1, i0 + 1)
    f = k - i0
    return tuple(int(round(a + (b - a) * f)) for a, b in zip(keys[i0], keys[i1]))


def _sparkle(cv: _Cv, T: _Tones, t: float, p: dict) -> None:
    cx, cy = (cv.w - 1) // 2, (cv.h - 1) // 2
    scale = max(1.0, (min(cv.w, cv.h) - 4) / 12.0)
    plus, diag, core = _keyed(_SPARKLE_KEYS, t)
    _star(cv, T, "glow", cx, cy, int(round(plus * scale)), int(round(diag * scale)), core)


def _heal_params(w: int, h: int, rng: np.random.Generator) -> dict:
    crosses = [(0.5, 0.06, 3), (0.2 + float(rng.uniform(-0.02, 0.02)), 0.24, 2), (0.8 + float(rng.uniform(-0.02, 0.02)), 0.4, 2)]
    streaks = [(0.36, 0.14), (0.64, 0.3), (0.36, 0.52)]
    return {"crosses": crosses, "streaks": streaks}


def _plus(cv: _Cv, T: _Tones, group: str, cx: int, cy: int, arm: int) -> None:
    """A thin healing plus: arms `arm` px long, lit top-left arms, a bright centre."""
    if arm <= 0:
        return
    top = T.top(group)
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        for (x, y) in cv.ray(cx, cy, dx, dy, arm):
            cv.role[y, x] = T.r(group, 4 if (dx < 0 or dy < 0) else 3)
    if 0 <= cx < cv.w and 0 <= cy < cv.h:
        cv.role[cy, cx] = T.r(group, top if arm >= 2 else 4)
        if arm >= 2:
            for dx, dy in ((-1, 0), (0, -1)):
                cv.role[cy + dy, cx + dx] = T.r(group, top)


def _heal(cv: _Cv, T: _Tones, t: float, p: dict) -> None:
    w, h = cv.w, cv.h
    base_y = h - 3.0
    # ground glow: a flat lens that opens, then closes by shrinking
    if t < 0.6:
        g = 0.45 + 0.55 * _ease_out(t / 0.2) if t < 0.2 else 1.0 - (t - 0.2) / 0.4
        rx = w * 0.38 * max(0.25, g)
        if rx >= 2.0:
            outer = cv.ellipse(w / 2.0, base_y, rx, 1.5)
            cv.put(outer, T.r("glow", 3))
            cv.put(cv.ellipse(w / 2.0, base_y - 0.5, max(1.0, rx * 0.6), 1.0) & outer, T.r("glow", 5))
    # healing pluses rise in a column, each swelling then shrinking away
    for xf, start, size in p["crosses"]:
        u = (t - start) / 0.6
        if not 0.0 <= u <= 1.0:
            continue
        y = int(round(h * 0.72 - h * 0.56 * _ease_out(u)))
        arm = 1 if (u < 0.12 or u > 0.86) else (size if 0.25 <= u <= 0.7 else 2)
        _plus(cv, T, "glow", int(round((w - 1) * xf)), y, min(arm, size))
    # light motes in the gaps between the pluses
    occupied = cv.role > 0
    near = occupied | _shift(occupied, 1, 0) | _shift(occupied, -1, 0) | _shift(occupied, 2, 0) | _shift(occupied, -2, 0)
    near = near | _shift(near, 0, 1) | _shift(near, 0, -1) | _shift(near, 0, 2) | _shift(near, 0, -2)
    for xf, start in p["streaks"]:
        u = (t - start) / 0.42
        if not 0.0 <= u <= 1.0:
            continue
        x = int(round((w - 1) * xf))
        ytop = int(round(h * 0.7 - h * 0.55 * _ease_out(u)))
        run = [(ytop + k, x) for k in range(3 if u < 0.6 else 2) if 1 <= ytop + k < h - 1]
        if run and not any(near[y, x_] for y, x_ in run):
            for k, (y, x_) in enumerate(run):
                cv.role[y, x_] = T.r("glow", 5 if k < 2 else 4)


def _pickup_params(w: int, h: int, rng: np.random.Generator) -> dict:
    angles = [-90 + d + float(rng.uniform(-5, 5)) for d in (-64, -24, 24, 64)]
    return {"angles": [math.radians(a) for a in angles]}


# keyed collect flash, (axis ray, diagonal ray, core) per frame of 8: the star peaks on frame 2 and is
# gone by frame 5 while four glints fly up and out of it
_PICKUP_STAR = ((2, 0, 0), (4, 1, 1), (6, 2, 2), (2, 0, 1), (1, 0, 0), (0, 0, 0), (0, 0, 0), (0, 0, 0))


def _diamond(cv: _Cv, T: _Tones, group: str, x: float, y: float, rad: int) -> None:
    """A glint: a diamond of radius `rad` (lit top-left, hot centre); radius 0 is a 3 px plus."""
    cx, cy = int(math.floor(x)), int(math.floor(y))
    d = np.abs(cv.X - (cx + 0.5)) + np.abs(cv.Y - (cy + 0.5))
    if rad <= 0:
        cv.role[d <= 1.01] = T.r(group, 4)
        return
    body = d <= rad + 0.01
    cv.role[body] = T.r(group, 3)
    cv.role[body & (cv.X - (cx + 0.5) + cv.Y - (cy + 0.5) <= 0)] = T.r(group, 4)
    cv.role[d <= max(0, rad - 1) + 0.01] = T.r(group, T.top(group))


def _pickup(cv: _Cv, T: _Tones, t: float, p: dict) -> None:
    S = cv.S
    cx, cy = (cv.w - 1) // 2, int(round(cv.h * 0.6)) - 1
    plus, diag, core = _keyed(_PICKUP_STAR, t)
    scale = max(1.0, (S - 4) / 20.0)
    if plus or core:
        _star(cv, T, "glow", cx, cy, int(round(plus * scale)), int(round(diag * scale)), core)
    if t >= 0.36:
        u = (t - 0.36) / 0.64
        for j, a in enumerate(p["angles"]):
            dist = S * (0.3 + 0.14 * _ease_out(u)) * (1.0 if j in (1, 2) else 0.9)
            x = cx + 0.5 + math.cos(a) * dist
            y = max(3.0, cy + 0.5 + math.sin(a) * dist - S * 0.06 * u)
            _diamond(cv, T, "glow", x, y, 1 if u < 0.12 else (2 if u < 0.45 else (1 if u < 0.85 else 0)))


_STANDALONE = {
    "impact": (_impact_params, _impact),
    "slash_arc": (_slash_params, _slash_arc),
    "explosion": (_explosion_params, _explosion),
    "smoke_puff": (_smoke_params, _smoke_puff),
    "sparkle": (_sparkle_params, _sparkle),
    "dust_puff": (_dust_params, _dust_puff),
    "heal": (_heal_params, _heal),
    "pickup": (_pickup_params, _pickup),
}


def _despeckle(role: np.ndarray, passes: int = 3) -> np.ndarray:
    """Give every pixel with no 8-neighbour of its own role the most common neighbouring role (ties:
    the role closest to its own), in scan order and in place so two lone pixels never just swap, until
    each tone forms clusters of at least 2 px (P2)."""
    role = role.copy()
    h, w = role.shape
    dirs = [(dy, dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx]
    for _ in range(passes):
        changed = False
        for y in range(h):
            for x in range(w):
                v = int(role[y, x])
                if v <= 0:
                    continue
                vals = [int(role[y + dy, x + dx]) for dy, dx in dirs if 0 <= y + dy < h and 0 <= x + dx < w]
                if v in vals:
                    continue
                vals = [k for k in vals if k > 0]
                if not vals:
                    continue
                counts = {k: vals.count(k) for k in set(vals)}
                role[y, x] = min(counts, key=lambda k: (-counts[k], abs(k - v), k))
                changed = True
        if not changed:
            break
    return role


def _clean_rgba(arr: np.ndarray) -> np.ndarray:
    """Final colour-space cleanup: no checkerboards (P3) and no lone pixels (P2), alternated until stable."""
    out = arr
    for _ in range(4):
        out = _dechecker(out)
        op = out[..., 3] >= 128
        key = np.where(op, (out[..., 0].astype(np.int64) << 16) | (out[..., 1].astype(np.int64) << 8)
                       | out[..., 2].astype(np.int64), -1)
        fixed = _despeckle(key + 1, passes=2) - 1
        if np.array_equal(fixed, key):
            break
        out = out.copy()
        ch = (fixed != key) & op
        out[ch, 0] = (fixed[ch] >> 16) & 255
        out[ch, 1] = (fixed[ch] >> 8) & 255
        out[ch, 2] = fixed[ch] & 255
    return out


def _dechecker(arr: np.ndarray, max_passes: int = 6) -> np.ndarray:
    """Remove two-colour 2x2 checkerboards (P3): a 1 px diagonal between two runs of one colour (a thin
    stroke and its contour) becomes a 4-connected staircase by giving one corner pixel the stroke colour.
    Contour pixels (`#000000` or the darkest of the two) are the ones that yield."""
    out = arr.copy()
    h, w = out.shape[:2]
    for _ in range(max_passes):
        op = out[..., 3] >= 128
        k = (out[..., 0].astype(np.int64) << 16) | (out[..., 1].astype(np.int64) << 8) | out[..., 2].astype(np.int64)
        p, q, r, s_ = k[:-1, :-1], k[:-1, 1:], k[1:, :-1], k[1:, 1:]
        allop = op[:-1, :-1] & op[:-1, 1:] & op[1:, :-1] & op[1:, 1:]
        chk = allop & (p == s_) & (q == r) & (p != q)
        if not chk.any():
            break
        for y, x in zip(*np.nonzero(chk)):
            a, b = out[y, x, :3].copy(), out[y, x + 1, :3].copy()
            if not ((k[y, x] == k[y + 1, x + 1]) and (k[y, x + 1] == k[y + 1, x]) and k[y, x] != k[y, x + 1]):
                continue  # already fixed by a neighbouring block this pass
            if _lum(tuple(int(v) for v in a)) <= _lum(tuple(int(v) for v in b)):
                out[y, x, :3] = b          # the darker pair (contour) yields one pixel to the stroke
            else:
                out[y, x + 1, :3] = a
            k[y, x] = (int(out[y, x, 0]) << 16) | (int(out[y, x, 1]) << 8) | int(out[y, x, 2])
            k[y, x + 1] = (int(out[y, x + 1, 0]) << 16) | (int(out[y, x + 1, 1]) << 8) | int(out[y, x + 1, 2])
    return out


def _makes_checker(out: np.ndarray, op: np.ndarray, y: int, x: int, rgb: tuple[int, int, int]) -> bool:
    """Whether painting `rgb` at (y, x) would complete a two-colour 2x2 checkerboard (P3)."""
    h, w = op.shape

    def col(yy: int, xx: int):
        if (yy, xx) == (y, x):
            return rgb
        return tuple(int(v) for v in out[yy, xx, :3]) if op[yy, xx] else None

    for y0 in (y - 1, y):
        for x0 in (x - 1, x):
            if y0 < 0 or x0 < 0 or y0 + 1 >= h or x0 + 1 >= w:
                continue
            p, q, r, s_ = col(y0, x0), col(y0, x0 + 1), col(y0 + 1, x0), col(y0 + 1, x0 + 1)
            if None not in (p, q, r, s_) and p == s_ and q == r and p != q:
                return True
    return False


def _seal_contour(arr: np.ndarray, contour_of: dict[tuple[int, int, int], tuple[int, int, int]]) -> np.ndarray:
    """Close the contour after the colour cleanup: a body pixel 4-adjacent to transparency gets its contour
    tone painted outside it (unless that would make a checkerboard: the dechecker's corner stays), and a body
    pixel on the canvas edge (no room outside) becomes its contour tone. `contour_of` maps a body colour to its
    contour colour (the cleanup can move a ring pixel into the stroke, which opened holes)."""
    out = arr.copy()
    h, w = out.shape[:2]
    contours = set(contour_of.values())
    for _ in range(3):
        op = out[..., 3] >= 128
        changed = False
        for y, x in zip(*np.nonzero(op)):
            c = tuple(int(v) for v in out[y, x, :3])
            if c in contours or c not in contour_of:
                continue
            ring = contour_of[c]
            for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                ny, nx = y + dy, x + dx
                if not (0 <= ny < h and 0 <= nx < w):
                    out[y, x, :3] = ring  # no room outside the canvas: the edge pixel is the contour
                    changed = True
                    break
                if not op[ny, nx] and not _makes_checker(out, op, ny, nx, ring):
                    out[ny, nx, :3] = ring
                    out[ny, nx, 3] = 255
                    op[ny, nx] = True
                    changed = True
        if not changed:
            break
    return out


def _render_fx(role: np.ndarray, T: _Tones, outline: str) -> Image.Image:
    """Role map -> binary-alpha RGBA: despeckle, drop specks, then the 1 px contour per `outline`."""
    role = role.copy()
    h, w = role.shape
    if outline != "none":
        role[0, :] = role[-1, :] = 0
        role[:, 0] = role[:, -1] = 0
    role = _despeckle(role)
    mask = _drop_specks(role > 0)
    role[~mask] = 0
    if not mask.any():  # never emit an empty frame: keep the brightest tone at the centre
        cy, cx = h // 2, w // 2
        g = next(iter(T.levels))
        role[cy, cx] = T.r(g, T.top(g))
        mask[cy, cx] = True
    cols = np.array(T.colors, dtype=np.uint8)
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[mask, :3] = cols[role[mask]]
    arr[mask, 3] = 255
    if outline == "none":
        return Image.fromarray(_clean_rgba(arr), "RGBA")
    ring = _neighbors4(mask) & ~mask
    if outline == "black":
        arr[ring] = (0, 0, 0, 255)
        body = {tuple(int(v) for v in c): (0, 0, 0) for c in cols}
        return Image.fromarray(_seal_contour(_clean_rgba(arr), body), "RGBA")
    # ramp contour: the darkest contour tone among the 4-neighbours' groups, then smoothed along the ring
    contour = np.array([T.contour(r) if r else 0 for r in range(len(T.colors))], dtype=np.int16)
    lum = np.array([_lum(c) for c in T.colors])
    p = np.pad(np.where(mask, contour[role], 0), 1, constant_values=0)
    cand = np.stack([p[:-2, 1:-1], p[2:, 1:-1], p[1:-1, :-2], p[1:-1, 2:]])
    key = np.where(cand > 0, lum[cand], 9.0)
    pick = np.take_along_axis(cand, np.argmin(key, axis=0)[None], axis=0)[0]
    ring_role = np.where(ring, pick, 0).astype(np.int16)
    ring_role = np.where(ring, _despeckle(ring_role, passes=2), 0)
    arr[ring, :3] = cols[ring_role[ring]]
    arr[ring, 3] = 255
    body = {}
    for r in range(1, len(T.colors)):
        if contour[r] > 0:
            body.setdefault(tuple(int(v) for v in cols[r]), tuple(int(v) for v in cols[contour[r]]))
    return Image.fromarray(_seal_contour(_clean_rgba(arr), body), "RGBA")


def _frame_durations(kind: str, n: int) -> list[int]:
    """Per-frame durations (ms) of `n` frames: the 8-key curve, resampled; loop length scales with n."""
    keys = FX_DURATIONS.get(kind)
    if keys is None:
        return [int(round(1000 / FX_FPS))] * n
    if n == len(keys):
        return list(keys)
    xs = np.linspace(0, len(keys) - 1, n)
    vals = np.interp(xs, np.arange(len(keys)), np.array(keys, dtype=float)) * len(keys) / max(n, 1)
    return [int(max(20, round(v / 10.0) * 10)) for v in vals]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def default_frames(kind: str) -> int:
    """Frames an effect is keyed on: 8 for standalone effects, 6 for sprite-derived ones."""
    return FX_STANDALONE_FRAMES if kind in STANDALONE_FX_KINDS else FX_SPRITE_FRAMES


def generate_fx_frames(
    kind: str,
    src: Image.Image | None = None,
    palette_path: str | None = None,
    frames: int | None = None,
    size: tuple[int, int] | None = None,
    seed: int = 0,
    outline: str = "ramp",
) -> tuple[dict[str, Image.Image], dict]:
    """Render deterministic frames of effect `kind`; returns `({name: image}, meta)`.

    `frames` defaults to :func:`default_frames` (8 keyed frames for standalone effects, 6 for sprite
    effects); other counts resample the same motion. Sprite effects (:data:`SPRITE_FX_KINDS`) need
    `src` and reuse only its colors (plus the colors of `palette_path` when given). Standalone effects
    (:data:`STANDALONE_FX_KINDS`) draw on a `size` canvas (default :data:`FX_DEFAULT_SIZES`) from the
    palette's material ramps; `outline` sets their 1 px contour: ``"ramp"`` (default, the darkest tone
    of the effect's own ramp), ``"black"`` (`#000000`) or ``"none"``. Frame names are `<kind>_00`, ...
    ``meta["animation"]`` holds `frames`, `fps` (the mean rate), `loop` and `durations` (ms per frame).
    """
    if kind not in FX_KINDS:
        raise InputError(f"unknown fx kind {kind!r}; expected one of {', '.join(FX_KINDS)}", param="kinds")
    if outline not in FX_OUTLINES:
        raise InputError(f"unknown fx outline {outline!r}; expected one of {', '.join(FX_OUTLINES)}", param="outline")
    if frames is None:
        frames = default_frames(kind)
    if isinstance(frames, bool) or int(frames) < 1:
        raise InputError(f"frames must be >= 1, got {frames!r}", param="frame_count")
    if int(frames) > FX_MAX_FRAMES:
        raise InputError(f"frames must be <= {FX_MAX_FRAMES}, got {frames!r}", param="frame_count")
    n = int(frames)
    pal_cols = _palette_cols(palette_path)
    names = [f"{kind}_{i:02d}" for i in range(n)]
    if kind in SPRITE_FX_KINDS:
        if src is None:
            raise InputError(f"fx '{kind}' is sprite-derived and needs a source sprite (src)", param="source")
        arr = np.array(src.convert("RGBA"))
        arr[..., 3] = np.where(arr[..., 3] >= 128, 255, 0).astype(np.uint8)
        arr[arr[..., 3] == 0] = 0
        if arr.shape[0] > FX_MAX_SIDE or arr.shape[1] > FX_MAX_SIDE:
            raise InputError(f"source sprite must be at most {FX_MAX_SIDE}x{FX_MAX_SIDE}, "
                             f"got {arr.shape[1]}x{arr.shape[0]}", param="source")
        if not (arr[..., 3] > 0).any():
            raise InputError("source sprite has no opaque pixels", param="source")
        pool = _pool(arr, pal_cols)
        if kind == "hitflash":
            imgs = _fx_hitflash(arr, pool, n)
        elif kind == "dissolve":
            imgs = _dissolve_frames(arr, pool, n, seed)
        elif kind == "spawn":
            imgs = _dissolve_frames(arr, pool, n, seed)[::-1]
        elif kind == "shatter":
            imgs = _fx_shatter(arr, pool, n, seed)
        elif kind == "afterimage":
            imgs = _fx_afterimage(arr, pool, n)
        else:
            imgs = _fx_outline_pulse(arr, pool, n)
        fsize = (arr.shape[1], arr.shape[0])
        durations = [int(round(1000 / FX_FPS))] * n
    else:
        if size is None:
            size = FX_DEFAULT_SIZES[kind]
        fw, fh = (int(v) for v in size)
        if fw < 5 or fh < 5:
            raise InputError(f"fx '{kind}' needs a canvas of at least 5x5, got {fw}x{fh}", param="size")
        if fw > FX_MAX_SIDE or fh > FX_MAX_SIDE:
            raise InputError(f"fx '{kind}' canvas must be at most {FX_MAX_SIDE}x{FX_MAX_SIDE}, got {fw}x{fh}",
                             param="size")
        tones = _Tones(kind, palette_path)
        setup, draw = _STANDALONE[kind]
        params = setup(fw, fh, np.random.default_rng(seed))
        imgs = []
        for i in range(n):
            cv = _Cv(fw, fh)
            draw(cv, tones, _t(i, n), params)
            imgs.append(_render_fx(cv.role, tones, outline))
        fsize = (fw, fh)
        durations = _frame_durations(kind, n)
    out = dict(zip(names, imgs))
    used: set[RGB] = set()
    for im in imgs:
        a = np.asarray(im)
        px = a[..., :3][a[..., 3] > 0]
        used |= {tuple(int(v) for v in c) for c in np.unique(px.reshape(-1, 3), axis=0)} if len(px) else set()
    fps = round(1000.0 * n / max(1, sum(durations)), 3)
    meta = {
        "kind": kind,
        "frames": n,
        "frame_names": names,
        "size": [fsize[0], fsize[1]],
        "seed": int(seed),
        "palette": palette_path,
        "sprite_derived": kind in SPRITE_FX_KINDS,
        "outline": None if kind in SPRITE_FX_KINDS else outline,
        "colors_used": sorted("#%02x%02x%02x" % c for c in used),
        "animation": {"frames": names, "fps": FX_FPS if kind in SPRITE_FX_KINDS else fps,
                      "loop": kind in FX_LOOPS, "durations": durations},
    }
    return out, meta


def _parse_kinds(kinds) -> list[str]:
    if isinstance(kinds, str):
        items = [k.strip() for k in kinds.split(",") if k.strip()]
    else:
        items = [str(k).strip() for k in kinds if str(k).strip()]
    if not items:
        raise InputError(f"no fx kinds given; choose from {', '.join(FX_KINDS)}", param="kinds")
    bad = [k for k in items if k not in FX_KINDS]
    if bad:
        raise InputError(f"unknown fx kind(s) {', '.join(bad)}; choose from {', '.join(FX_KINDS)}", param="kinds")
    return list(dict.fromkeys(items))


def _write_timing(out_dir: str, stem: str, frame_files: dict[str, str], animations: dict[str, dict],
                  sizes: dict[str, list[int]]) -> str:
    """Write (or merge into) ``<out_dir>/<stem>.anim.json``, the `mode8 anim` timing sidecar that
    `mode8 export` / `import` read, so each effect keeps its fps, loop flag and per-frame durations."""
    from . import __version__
    from ._fsio import write_json

    path = os.path.join(out_dir, f"{stem}{FX_TIMING_SUFFIX}")
    doc = {"schema": "mode8.anim/1", "mode8_version": __version__, "rig": None, "facing": None,
           "size": None, "prefix": stem, "source": "fx", "frames": {}, "animations": {}}
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as fh:
                old = json.load(fh)
            if isinstance(old, dict) and old.get("source") == "fx" and str(old.get("schema", "")).startswith("mode8.anim/"):
                doc["frames"].update(old.get("frames") or {})
                doc["animations"].update(old.get("animations") or {})
        except (OSError, ValueError):
            pass
    doc["frames"].update(frame_files)
    doc["animations"].update(animations)
    doc["sizes"] = sizes
    write_json(path, doc)
    return path


def generate_fx(
    kinds,
    out_dir: str,
    source: str | None = None,
    palette: str | None = None,
    frame_count: int | None = None,
    size: tuple[int, int] | None = None,
    seed: int = 0,
    prefix: str | None = None,
    sheet: str | None = None,
    sheet_cols: int = 12,
    outline: str = "ramp",
    timing: bool = True,
) -> dict:
    """Write every frame of each effect in `kinds` to `out_dir` and return a JSON-friendly report.

    Files are `<prefix>_<kind>_NN.png` (or `<kind>_NN.png` without a prefix). `frame_count` None uses
    each kind's keyed count (:func:`default_frames`). `outline` is the standalone contour policy
    (:data:`FX_OUTLINES`). With `timing` (default) the per-frame durations, fps and loop flags are also
    written to `<prefix or "fx">.anim.json` (a `mode8 anim` timing sidecar; merged when it exists), so
    `mode8 export` of the folder keeps them; the report names it `timing_sidecar`. `sheet` saves a
    zoomed contact sheet of all frames (one banner-headed section per kind, wrapped at `sheet_cols`
    columns and 1600px). Sprite-derived kinds need `source` (a master sprite PNG). `palette` is a
    bundled palette name or a palette file path.
    """
    palette_path, sheet_path = palette, sheet
    kinds_l = _parse_kinds(kinds)
    needs_src = [k for k in kinds_l if k in SPRITE_FX_KINDS]
    if needs_src and not source:
        raise InputError(f"fx kind(s) {', '.join(needs_src)} need a source sprite (--source master.png)", param="source")
    if outline not in FX_OUTLINES:
        raise InputError(f"unknown fx outline {outline!r}; expected one of {', '.join(FX_OUTLINES)}", param="outline")
    if prefix is not None and not prefix.strip():
        prefix = None
    if prefix is not None:
        validate_output_name(prefix, "fx prefix")
    frames = None if frame_count is None else as_int(frame_count, "frame_count", 1, FX_MAX_FRAMES)
    master: Image.Image | None = None
    if source:
        with Image.open(require_file(source, "fx source sprite")) as im:
            master = im.convert("RGBA")
    pal = palette_path
    if isinstance(pal, (str, os.PathLike)):
        pal = resolve_palette(os.fspath(pal)) if pal else None
    elif pal is not None:
        pal = [[int(v) for v in row] for row in palette_colors(pal)]
    os.makedirs(out_dir, exist_ok=True)
    files: list[str] = []
    frame_names: list[str] = []
    animations: dict[str, dict] = {}
    all_frames: dict[str, Image.Image] = {}
    per_kind: dict[str, dict] = {}
    frame_files: dict[str, str] = {}
    for kind in kinds_l:
        imgs, meta = generate_fx_frames(kind, src=master if kind in SPRITE_FX_KINDS else None, palette_path=pal,
                                        frames=frames, size=size, seed=seed, outline=outline)
        for fname, im in imgs.items():
            stem = f"{prefix}_{fname}" if prefix else fname
            fp = os.path.join(out_dir, f"{stem}.png")
            im.save(fp)
            files.append(fp)
            frame_names.append(fname)
            frame_files[fname] = os.path.basename(fp)
            all_frames[fname] = im
        animations[kind] = meta["animation"]
        per_kind[kind] = {k: meta[k] for k in ("size", "frames", "colors_used", "sprite_derived", "outline")}
    timing_path = None
    if timing:
        timing_path = _write_timing(out_dir, prefix or "fx", frame_files, animations,
                                    {k: per_kind[k]["size"] for k in kinds_l})
    sheet = None
    if sheet_path:
        items: list[tuple[str, Image.Image]] = [("source", master)] if master is not None else []
        items += list(all_frames.items())
        groups = [(kind, list(animations[kind]["frames"])) for kind in kinds_l]
        render_contact_sheet(items, sheet_path, max_cols=sheet_cols, groups=groups, header=prefix or "fx")
        sheet = sheet_path
    return {
        "kinds": kinds_l,
        "out_dir": out_dir,
        "source": source,
        "palette": pal,
        "seed": int(seed),
        "frame_count": None if frames is None else int(frames),
        "outline": outline,
        "files": files,
        "frame_names": frame_names,
        "animations": animations,
        "effects": per_kind,
        "timing_sidecar": timing_path,
        "sheet": sheet,
    }


__all__ = [
    "FX_DEFAULT_SIZES",
    "FX_DURATIONS",
    "FX_KINDS",
    "FX_MAX_FRAMES",
    "FX_MAX_SIDE",
    "FX_OUTLINES",
    "SPRITE_FX_KINDS",
    "STANDALONE_FX_KINDS",
    "default_frames",
    "generate_fx",
    "generate_fx_frames",
]
