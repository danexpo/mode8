"""mode8.fx: Deterministic, palette-locked VFX frame kit.

Sprite-derived effects (need a master sprite, reuse only its colors / the locked palette):
  hitflash, dissolve, spawn, shatter, afterimage, outline_pulse.
Standalone effects (drawn from scratch, palette-mapped when a palette is given, crisp 1px #000000 outline):
  impact, slash_arc, explosion, smoke_puff, sparkle.

Every frame has binary alpha ({0, 255}), never introduces off-palette colors and is free of stray
1-2px specks, so it passes :func:`mode8.lint.lint_image` against the same palette.
"""
from __future__ import annotations

import math
import os
import re

import numpy as np
from PIL import Image

from .errors import InputError, as_int, require_file, validate_output_name
from .limits import MAX_FX_FRAMES, MAX_FX_SIDE
from .lint import components
from .pixelize import load_palette, nearest_palette, palette_colors, resolve_palette, srgb_to_oklab
from .recolor import _hue_dist, _lch, _ramp_hue, _ramp_is_neutral, ramp_groups
from .sheet import render_contact_sheet

SPRITE_FX_KINDS = ("hitflash", "dissolve", "spawn", "shatter", "afterimage", "outline_pulse")
STANDALONE_FX_KINDS = ("impact", "slash_arc", "explosion", "smoke_puff", "sparkle")
FX_KINDS = SPRITE_FX_KINDS + STANDALONE_FX_KINDS

FX_DEFAULT_SIZES: dict[str, tuple[int, int]] = {
    "impact": (24, 24),
    "slash_arc": (32, 32),
    "explosion": (32, 32),
    "smoke_puff": (24, 24),
    "sparkle": (16, 16),
}
FX_LOOPS = {"afterimage", "outline_pulse", "sparkle"}
FX_MAX_FRAMES = MAX_FX_FRAMES  # mode8.limits
FX_MAX_SIDE = MAX_FX_SIDE
_PREFIX_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
FX_FPS = 12

RGB = tuple[int, int, int]
BLACK: RGB = (0, 0, 0)

_BAYER4 = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]], dtype=float)

# Default design ramps (dark -> light) for standalone effects; palette-mapped when a palette is given.
_RAMPS: dict[str, list[RGB]] = {
    "impact": [(244, 132, 28), (248, 200, 32), (252, 244, 184), (252, 252, 252)],
    "slash_arc": [(56, 88, 176), (124, 136, 168), (204, 212, 228), (252, 252, 252)],
    "explosion": [(64, 68, 88), (124, 136, 168), (168, 36, 0), (244, 132, 28), (248, 200, 32), (252, 252, 252)],
    "smoke_puff": [(64, 68, 88), (104, 112, 136), (156, 168, 184), (216, 224, 232)],
    "sparkle": [(248, 200, 32), (252, 244, 184), (252, 252, 252)],
}


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _t(i: int, n: int) -> float:
    return i / (n - 1) if n > 1 else 0.0


def _ease_out(t: float) -> float:
    return 1.0 - (1.0 - t) ** 2


def _lum(c: RGB) -> float:
    return float(srgb_to_oklab(np.array(c, dtype=float))[0])


def _palette_cols(palette_path: str | None) -> list[RGB] | None:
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


def _map_ramp(defaults: list[RGB], cols: list[RGB] | None) -> list[RGB]:
    """Map a dark->light design ramp onto `cols`: the closest distinct colors, kept in lightness order."""
    if cols is None:
        return list(defaults)
    k = len(defaults)
    lab_c = srgb_to_oklab(np.array(cols, dtype=float))
    lab_d = srgb_to_oklab(np.array(defaults, dtype=float))
    d = np.sqrt(((lab_c[:, None] - lab_d[None]) ** 2).sum(-1)).min(axis=1)
    best = [cols[i] for i in np.lexsort((np.arange(len(cols)), d))[:k]]
    best.sort(key=lambda c: (_lum(c), c))
    n = len(best)
    order = sorted(range(k), key=lambda i: (_lum(defaults[i]), i))
    out: list[RGB] = [BLACK] * k
    for rank, i in enumerate(order):  # with fewer colors than roles, lean bright so highlights stay highlights
        out[i] = best[min(n - 1, ((rank + 1) * n - 1) // k)]
    return out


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


def _render_roles(roles: np.ndarray, ramp: list[RGB]) -> Image.Image:
    """Turn a role map (0 = transparent, k = ramp[k-1]) into an outlined, speck-free RGBA frame."""
    h, w = roles.shape
    roles = roles.copy()
    roles[0, :] = roles[-1, :] = 0
    roles[:, 0] = roles[:, -1] = 0
    mask = _drop_specks(roles > 0)
    if not mask.any():  # never emit an empty frame: keep a single centre pixel
        cy, cx = h // 2, w // 2
        roles[cy, cx] = max(1, len(ramp))
        mask[cy, cx] = True
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    pal = np.array(ramp, dtype=np.uint8)
    arr[mask, :3] = pal[np.clip(roles[mask], 1, len(ramp)) - 1]
    arr[mask, 3] = 255
    ring = _neighbors4(mask) & ~mask
    arr[ring] = (0, 0, 0, 255)
    return Image.fromarray(arr, "RGBA")


def _grid(w: int, h: int, cx: float, cy: float) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    yy, xx = np.mgrid[0:h, 0:w].astype(float)
    dx, dy = xx + 0.5 - cx, yy + 0.5 - cy
    return dx, dy, np.hypot(dx, dy), np.arctan2(dy, dx)


def _bayer(h: int, w: int, cell: int = 1) -> np.ndarray:
    yy, xx = np.mgrid[0:h, 0:w]
    return (_BAYER4[(yy // cell) % 4, (xx // cell) % 4] + 0.5) / 16.0


def _draw_line(roles: np.ndarray, x0: float, y0: float, x1: float, y1: float, role_fn) -> None:
    """Rasterize a 1px line; `role_fn(u)` gives the role at fraction u in [0, 1] from start to end."""
    h, w = roles.shape
    steps = max(1, int(math.ceil(max(abs(x1 - x0), abs(y1 - y0)) * 2)))
    for s in range(steps + 1):
        u = s / steps
        x = int(math.floor(x0 + (x1 - x0) * u))
        y = int(math.floor(y0 + (y1 - y0) * u))
        if 0 <= x < w and 0 <= y < h:
            roles[y, x] = max(roles[y, x], role_fn(u))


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


def _dissolve_frames(arr: np.ndarray, pool: list[RGB], n: int) -> list[Image.Image]:
    h, w = arr.shape[:2]
    thr = _bayer(h, w, cell=2)
    bright = pool[-1]
    op = arr[..., 3] >= 128
    frames = []
    for i in range(n):
        p = _t(i, n) * 15.0 / 16.0
        nxt = _t(i + 1, n) * 15.0 / 16.0 if i < n - 1 else 2.0
        out = arr.copy()
        gone = op & (thr < p)
        out[gone] = 0
        if i > 0:
            ember = op & (thr >= p) & (thr < nxt)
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
# Standalone effects (role maps: 0 transparent, 1..k = ramp index dark -> light)
# ---------------------------------------------------------------------------

def _spike_role(u: float, t: float) -> int:
    """Spike shading: hot tip while the burst is young, cooling toward the base and over time."""
    if u > 0.66:
        return 4 if t < 0.6 else 3
    if u > 0.33:
        return 3 if t < 0.8 else 2
    return 2 if t < 0.6 else 1


def _fx_impact(w: int, h: int, n: int, rng: np.random.Generator) -> list[np.ndarray]:
    cx, cy = w / 2.0, h / 2.0
    rmax = min(w, h) / 2.0 - 1.5
    k = 8
    angles = [2 * math.pi * j / k + float(rng.uniform(-0.18, 0.18)) for j in range(k)]
    lens = [float(rng.uniform(0.7, 1.0)) if j % 2 == 0 else float(rng.uniform(0.45, 0.7)) for j in range(k)]
    out = []
    for i in range(n):
        t = _t(i, n)
        roles = np.zeros((h, w), dtype=int)
        _, _, r, _ = _grid(w, h, cx, cy)
        core = rmax * 0.32 * (1.0 - t * 1.6)
        if core > 0.6:
            roles[r <= core] = 4
            roles[(r > core) & (r <= core + 1.0)] = 3
        for a, ln in zip(angles, lens):
            r1 = rmax * ln * (0.35 + 0.65 * _ease_out(t))
            r0 = rmax * ln * max(0.0, 1.25 * t - 0.25) * 0.85
            if r1 - r0 < 1.0:
                r0 = r1 - 1.0
            _draw_line(roles, cx + math.cos(a) * r0, cy + math.sin(a) * r0, cx + math.cos(a) * r1,
                       cy + math.sin(a) * r1, lambda u, t=t: _spike_role(u, t))
        out.append(roles)
    return out


def _fx_slash_arc(w: int, h: int, n: int, rng: np.random.Generator) -> list[np.ndarray]:
    cx, cy = w * 0.42, h * 0.58
    R = min(w, h) * 0.44
    th_max = max(2.0, min(w, h) * 0.16)
    start, end = math.radians(-160.0), math.radians(30.0)
    _, _, r, ang = _grid(w, h, cx, cy)
    out = []
    for i in range(n):
        t = _t(i, n)
        head = start + (end - start) * _ease_out(min(1.0, t * 1.25))
        span = (end - start) * (0.55 * math.sin(math.pi * min(1.0, 0.15 + t * 0.85)) + 0.08)
        tail = head - span
        rel = (ang - tail) % (2 * math.pi)
        inside = rel <= span
        u = np.where(inside, rel / max(span, 1e-6), 0.0)  # 0 at tail, 1 at head
        thick = th_max * (0.25 + 0.75 * u) * (1.0 - 0.55 * t)
        band = inside & (r <= R) & (r >= R - np.maximum(1.0, thick))
        roles = np.zeros((h, w), dtype=int)
        depth = np.where(band, (R - r) / np.maximum(1.0, thick), 0.0)  # 0 outer edge, 1 inner edge
        lvl = np.where(u > 0.75, 4, np.where(depth < 0.4, 3, np.where(u > 0.35, 2, 1)))
        roles[band] = lvl[band]
        out.append(roles)
    return out


def _fx_explosion(w: int, h: int, n: int, rng: np.random.Generator) -> list[np.ndarray]:
    cx, cy = w / 2.0, h / 2.0
    R = min(w, h) / 2.0 - 1.5
    k = 6
    puffs = []
    for j in range(k):
        a = 2 * math.pi * j / k + float(rng.uniform(-0.3, 0.3))
        puffs.append((a, float(rng.uniform(0.45, 0.8)), float(rng.uniform(0.18, 0.26))))
    dx, dy, r, _ = _grid(w, h, cx, cy)
    thr = _bayer(h, w)
    out = []
    for i in range(n):
        t = _t(i, n)
        roles = np.zeros((h, w), dtype=int)
        # smoke / debris puffs drift outward and up, dissolving at the end
        if t >= 0.3:
            pt = (t - 0.3) / 0.7
            for a, dist, rad in puffs:
                pr = R * rad * (0.6 + 0.6 * pt) * (1.0 - 0.45 * pt * pt)
                px = cx + math.cos(a) * R * dist * (0.55 + 0.45 * pt)
                py = cy + math.sin(a) * R * dist * (0.55 + 0.45 * pt) - R * 0.25 * pt
                pd = np.hypot(dx + cx - px, dy + cy - py)
                disc = (pd <= pr) & (thr >= pt * 0.7)
                light = disc & ((dx + cx - px) + (dy + cy - py) < -pr * 0.3)
                roles[disc] = np.maximum(roles[disc], 1)
                roles[light] = np.maximum(roles[light], 2)
        # fire ring expanding and thinning out
        if 0.0 < t < 0.85:
            rr = R * 0.9 * _ease_out(t / 0.85)
            width = max(1.0, 3.5 * (1.0 - t))
            ring = (r <= rr) & (r >= rr - width) & (thr >= max(0.0, (t - 0.45)) * 1.6)
            inner = ring & (r < rr - width * 0.5)
            roles[ring] = np.maximum(roles[ring], 4)
            roles[inner] = np.maximum(roles[inner], 5)
            roles[ring & (r >= rr - 1.0) & (t > 0.4)] = 3
        # core flash
        core = R * (0.42 if t == 0 else 0.5 * (1.0 - t / 0.45))
        if core > 0.8:
            roles[r <= core] = 6
            roles[(r > core) & (r <= core + 1.2)] = np.maximum(roles[(r > core) & (r <= core + 1.2)], 5)
        out.append(roles)
    return out


def _fx_smoke_puff(w: int, h: int, n: int, rng: np.random.Generator) -> list[np.ndarray]:
    base_y = h * 0.72
    k = 3
    puffs = [(w * (0.3 + 0.2 * j) + float(rng.uniform(-1.0, 1.0)), float(rng.uniform(0.0, 0.2)),
              float(rng.uniform(0.16, 0.22))) for j in range(k)]
    yy, xx = np.mgrid[0:h, 0:w].astype(float) + 0.5
    thr = _bayer(h, w)
    out = []
    for i in range(n):
        t = _t(i, n)
        roles = np.zeros((h, w), dtype=int)
        for px, delay, rad in puffs:
            lt = min(1.0, max(0.0, (t - delay * 0.5) / (1.0 - delay * 0.5)))
            pr = min(w, h) * rad * (0.7 + 0.8 * lt)
            py = base_y - h * 0.45 * lt
            d = np.hypot(xx - px, yy - py)
            disc = d <= pr
            if lt > 0.55:  # thin into a ring, then break up
                disc &= d >= pr * (lt - 0.55) * 1.6
                disc &= thr >= (lt - 0.55) * 1.2
            hi = disc & ((xx - px) + (yy - py) < -pr * 0.35)
            lo = disc & ((xx - px) + (yy - py) > pr * 0.45)
            roles[disc] = np.maximum(roles[disc], 2 if lt < 0.6 else 1)
            roles[hi] = np.maximum(roles[hi], 4 if lt < 0.4 else 3)
            roles[lo & (roles == 2)] = 1
        out.append(roles)
    return out


def _fx_sparkle(w: int, h: int, n: int, rng: np.random.Generator) -> list[np.ndarray]:
    cx, cy = (w - 1) // 2, (h - 1) // 2
    lmax = max(1, min(w, h) // 2 - 2)
    out = []
    for i in range(n):
        s = math.sin(math.pi * (i + 1) / (n + 1))
        ln = int(round(s * lmax))
        roles = np.zeros((h, w), dtype=int)
        roles[cy, cx] = 3
        for step in range(1, ln + 1):
            role = 3 if step <= max(1, ln // 3) else (2 if step <= (2 * ln) // 3 + 1 else 1)
            for ddx, ddy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                x, y = cx + ddx * step, cy + ddy * step
                if 0 <= x < w and 0 <= y < h:
                    roles[y, x] = role
        if s > 0.7 and ln >= 3:
            for ddx, ddy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
                roles[cy + ddy, cx + ddx] = 2
        out.append(roles)
    return out


_STANDALONE = {
    "impact": _fx_impact,
    "slash_arc": _fx_slash_arc,
    "explosion": _fx_explosion,
    "smoke_puff": _fx_smoke_puff,
    "sparkle": _fx_sparkle,
}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def generate_fx_frames(
    kind: str,
    src: Image.Image | None = None,
    palette_path: str | None = None,
    frames: int = 6,
    size: tuple[int, int] | None = None,
    seed: int = 0,
) -> tuple[dict[str, Image.Image], dict]:
    """Render `frames` deterministic frames of effect `kind`; returns `({name: image}, meta)`.

    Sprite effects (:data:`SPRITE_FX_KINDS`) need `src` and reuse only its colors (plus the colors of
    `palette_path` when given). Standalone effects (:data:`STANDALONE_FX_KINDS`) draw on a `size`
    canvas (default :data:`FX_DEFAULT_SIZES`) with a crisp 1px `#000000` outline; with `palette_path`
    every interior pixel is a palette color. Frame names are `<kind>_00`, `<kind>_01`, ...
    """
    if kind not in FX_KINDS:
        raise InputError(f"unknown fx kind {kind!r}; expected one of {', '.join(FX_KINDS)}", param="kinds")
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
            imgs = _dissolve_frames(arr, pool, n)
        elif kind == "spawn":
            imgs = _dissolve_frames(arr, pool, n)[::-1]
        elif kind == "shatter":
            imgs = _fx_shatter(arr, pool, n, seed)
        elif kind == "afterimage":
            imgs = _fx_afterimage(arr, pool, n)
        else:
            imgs = _fx_outline_pulse(arr, pool, n)
        fsize = (arr.shape[1], arr.shape[0])
    else:
        if size is None:
            size = FX_DEFAULT_SIZES[kind]
        fw, fh = (int(v) for v in size)
        if fw < 5 or fh < 5:
            raise InputError(f"fx '{kind}' needs a canvas of at least 5x5, got {fw}x{fh}", param="size")
        if fw > FX_MAX_SIDE or fh > FX_MAX_SIDE:
            raise InputError(f"fx '{kind}' canvas must be at most {FX_MAX_SIDE}x{FX_MAX_SIDE}, got {fw}x{fh}",
                             param="size")
        ramp = _map_ramp(_RAMPS[kind], pal_cols)
        rng = np.random.default_rng(seed)
        imgs = [_render_roles(roles, ramp) for roles in _STANDALONE[kind](fw, fh, n, rng)]
        fsize = (fw, fh)
    out = dict(zip(names, imgs))
    used: set[RGB] = set()
    for im in imgs:
        a = np.asarray(im)
        px = a[..., :3][a[..., 3] > 0]
        used |= {tuple(int(v) for v in c) for c in np.unique(px.reshape(-1, 3), axis=0)} if len(px) else set()
    meta = {
        "kind": kind,
        "frames": n,
        "frame_names": names,
        "size": [fsize[0], fsize[1]],
        "seed": int(seed),
        "palette": palette_path,
        "sprite_derived": kind in SPRITE_FX_KINDS,
        "colors_used": sorted("#%02x%02x%02x" % c for c in used),
        "animation": {"frames": names, "fps": FX_FPS, "loop": kind in FX_LOOPS},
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


def generate_fx(
    kinds,
    out_dir: str,
    source: str | None = None,
    palette: str | None = None,
    frame_count: int = 6,
    size: tuple[int, int] | None = None,
    seed: int = 0,
    prefix: str | None = None,
    sheet: str | None = None,
    sheet_cols: int = 12,
) -> dict:
    """Write every frame of each effect in `kinds` to `out_dir` and return a JSON-friendly report.

    Files are `<prefix>_<kind>_NN.png` (or `<kind>_NN.png` without a prefix). `sheet` saves a
    zoomed contact sheet of all frames (one banner-headed section per kind, wrapped at `sheet_cols`
    columns and 1600px). Sprite-derived kinds need `source` (a master sprite PNG). `palette` is a
    bundled palette name or a palette file path.
    """
    palette_path, sheet_path = palette, sheet
    kinds_l = _parse_kinds(kinds)
    needs_src = [k for k in kinds_l if k in SPRITE_FX_KINDS]
    if needs_src and not source:
        raise InputError(f"fx kind(s) {', '.join(needs_src)} need a source sprite (--source master.png)", param="source")
    if prefix is not None and not prefix.strip():
        prefix = None
    if prefix is not None:
        validate_output_name(prefix, "fx prefix")
    frames = as_int(frame_count, "frame_count", 1, FX_MAX_FRAMES)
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
    for kind in kinds_l:
        imgs, meta = generate_fx_frames(kind, src=master if kind in SPRITE_FX_KINDS else None, palette_path=pal,
                                        frames=frames, size=size, seed=seed)
        for fname, im in imgs.items():
            stem = f"{prefix}_{fname}" if prefix else fname
            fp = os.path.join(out_dir, f"{stem}.png")
            im.save(fp)
            files.append(fp)
            frame_names.append(fname)
            all_frames[fname] = im
        animations[kind] = meta["animation"]
        per_kind[kind] = {k: meta[k] for k in ("size", "frames", "colors_used", "sprite_derived")}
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
        "frame_count": int(frames),
        "files": files,
        "frame_names": frame_names,
        "animations": animations,
        "effects": per_kind,
        "sheet": sheet,
    }


__all__ = [
    "FX_DEFAULT_SIZES",
    "FX_KINDS",
    "FX_MAX_FRAMES",
    "FX_MAX_SIDE",
    "SPRITE_FX_KINDS",
    "STANDALONE_FX_KINDS",
    "generate_fx",
    "generate_fx_frames",
]
