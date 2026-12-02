"""mode8.drafts: shaded pose blockouts for draft-guided generation (20 archetypes).

A draft is the pose guide that `mode8 gen --draft` hands the image model, and the placeholder art of
the starter projects. Each archetype is a **blockout**: the figure is built from simple solids
(spheres, capsules, bevelled plates), each with a material role (skin, cloth, metal, leather, ...),
lit from the top-left and quantized to the material's ramp, so the draft shows proportions, a
readable silhouette with separated limbs, a visible weapon or prop, and three or more values per
material zone. Parts that overlap are separated by a darker contact line on the part behind.

The solids are vector shapes, so every archetype renders natively at any canvas size:
:data:`DRAFT_SIZES` holds the defaults and :data:`LEGACY_SIZES` the 8-bit sizes of Mode 8 1.0
(``make_draft_image(name, size=LEGACY_SIZES[name])``). :data:`ARCHETYPE_INFO` documents the view,
facing, matching animation rig and proportions of each archetype (side-view heroes are four heads
tall, the top-down hero three, the mech six).

Colors come from named material ramps (:mod:`mode8.ramps`): without a palette Mode 8's neutral
defaults (grey-blue cloth, tan skin, steel); with a palette its ``#ramp`` declarations, else ramps
derived from the palette by hue, so the draft stays palette-locked. Drafts never contain #000000
and keep a transparent 1px border so `add_outer_outline` fits inside the canvas; standing figures
have their lowest pixels on the last row inside that border. `_left`/`_right` variants are pixel
mirrors of one drawing; all drawings share one light direction (top-left, before mirroring).

:func:`make_draft_from_image` / :func:`draft_from_image` turn any concept render (flat or keyed
background) into a draft of a given size: stage 1 of the two-stage text-to-sprite path.
"""
from __future__ import annotations

import functools
import math
import os
from dataclasses import dataclass

import numpy as np
from PIL import Image

from .errors import InputError
from .limits import check_size

ARCHETYPES = (
    "humanoid_right",
    "humanoid_left",
    "quadruped_left",
    "quadruped_right",
    "boss_quadruped_left",
    "boss_quadruped_right",
    "flyer",
    "shrine",
    "slime",
    "knight_right",
    "knight_left",
    "adventurer_right",
    "adventurer_left",
    "topdown_hero",
    "portrait_bust",
    "isometric_block",
    "isometric_tower",
    "mech_right",
    "mech_left",
    "starfighter",
)

# --------------------------------------------------------------------------------------------
# Material roles -> mode8.ramps materials
# --------------------------------------------------------------------------------------------

# Each role is drawn with a 5-tone ramp (deep, shadow, mid, light, highlight). The first material
# of the chain that `mode8.ramps` resolves is used; later entries are fallbacks for palettes whose
# ramp for the first choice collides with a neighbouring role (see `_DISTINCT_FROM`).
ROLE_MATERIALS: dict[str, tuple[str, ...]] = {
    "skin": ("skin",),
    "hair": ("hair", "leather", "wood", "earth", "cloth_alt", "cloth"),
    "cloth": ("cloth",),
    "cloth2": ("cloth_alt", "cloth"),
    "metal": ("metal",),
    "leather": ("leather", "wood", "earth"),
    "brass": ("gold",),
    "wood": ("wood", "leather"),
    "fur": ("neutral", "stone"),
    "hide": ("earth", "leather", "wood"),
    "bone": ("bone",),
    "stone": ("stone",),
    "roof": ("brick", "wood"),
    "slime": ("foliage",),
    "gem": ("energy", "magic"),
    "flame": ("flame",),
    "plating": ("tech", "metal"),
    "armor": ("sand", "tech"),
    "ink": ("shadow",),
}
# Roles that sit next to each other in the drawings and must not share a ramp.
_DISTINCT_FROM = {"hair": "skin", "cloth2": "cloth", "leather": "skin", "hide": "bone", "armor": "metal"}
# Roles whose brightest tone is allowed as a specular highlight.
SPECULAR_ROLES = frozenset({"metal", "brass", "slime", "gem", "flame"})
ROLES = tuple(ROLE_MATERIALS)


def _mid_distance(a, b) -> float:
    from .ramps import oklab

    return float(np.linalg.norm(oklab(np.array(a[2], float)) - oklab(np.array(b[2], float))))


def draft_ramps(palette=None) -> dict[str, list[tuple[int, int, int]]]:
    """``{role: [5 RGB tones, dark -> light]}`` for every material role of the drafts.

    `palette` is None (Mode 8's neutral default ramps), a bundled palette name, a palette path or a
    color list. Ramps come from :func:`mode8.ramps.ramp` by material name, so a palette's ``#ramp``
    declarations decide; every color is a palette member and none is #000000.
    """
    return _ramps_for(palette, complete=False)


def _ramps_for(palette, complete: bool) -> dict[str, list[tuple[int, int, int]]]:
    key = palette if (palette is None or isinstance(palette, str)) else None
    if key is not None or palette is None:
        return {k: list(v) for k, v in _draft_ramps_cached(key, complete).items()}
    return _draft_ramps(palette, complete)


@functools.lru_cache(maxsize=64)
def _draft_ramps_cached(palette, complete=False):
    return _draft_ramps(palette, complete)


def _draft_ramps(palette, complete: bool = False) -> dict[str, list[tuple[int, int, int]]]:
    from .ramps import ramp

    out: dict[str, list[tuple[int, int, int]]] = {}
    pending = list(ROLE_MATERIALS)
    # resolve the roles others must differ from first
    pending.sort(key=lambda r: r in _DISTINCT_FROM)
    for role in pending:
        chain = ROLE_MATERIALS[role]
        other = out.get(_DISTINCT_FROM.get(role, ""))
        best = None
        for mat in chain:
            cols = [tuple(int(v) for v in c) for c in ramp(palette, mat, n=5)]
            if palette is not None and complete:
                cols = _complete_ramp(cols, palette)
            if best is None:
                best = cols
            if other is None or _mid_distance(cols, other) > 0.06:
                best = cols
                break
        out[role] = best
    return out


_HUE_BREAK = 70.0      # a ramp member whose hue is this far from the ramp's family belongs to another ramp
_MIN_STEP = 0.06       # smallest OKLab L step that reads as a separate value


def _complete_ramp(cols, palette) -> list[tuple[int, int, int]]:
    """Make a 5-tone material ramp show at least three values whenever the palette allows it, without
    mixing ramps: members of another hue family are dropped, then the ramp is extended at its dark end
    (and, if still short, its light end) with the palette color of a compatible hue (or a neutral)
    nearest the next value step. A region drawn from the result shades through one ramp, so it never
    alternates between two (P3, P5)."""
    from .pixelize import palette_colors
    from .ramps import hue_delta, oklch

    uniq = list(dict.fromkeys(tuple(int(v) for v in c) for c in cols))
    lch = oklch(np.array(uniq, float))
    chrom = lch[:, 1] > 0.04
    if chrom.sum() >= 2:
        fam = float(np.median(lch[chrom, 2]))
        # a near-black neutral under a colored material is the palette's shadow ramp, not this one
        keep = [i for i in range(len(uniq))
                if (chrom[i] and abs(hue_delta(fam, float(lch[i, 2]))) <= _HUE_BREAK)
                or (not chrom[i] and lch[i, 0] >= 0.3)]
    else:
        fam = float(lch[chrom, 2][0]) if chrom.any() else None
        keep = list(range(len(uniq)))
    ramp_cols = [uniq[i] for i in keep] or uniq
    ramp_cols.sort(key=lambda c: float(oklch(np.array(c, float))[0]))

    def n_values(cs):
        Ls = sorted(float(oklch(np.array(c, float))[0]) for c in cs)
        return 1 + sum(1 for a, b in zip(Ls, Ls[1:]) if b - a >= _MIN_STEP)

    if n_values(ramp_cols) >= 3:
        return _spread5(ramp_cols) if len(ramp_cols) != len(uniq) else list(cols)
    pal = [tuple(int(v) for v in c) for c in palette_colors(palette).tolist() if tuple(c) != (0, 0, 0)]
    if not pal:
        return list(cols)
    plch = oklch(np.array(pal, float))

    rl = oklch(np.array(ramp_cols, float))
    ramp_c = float(rl[:, 1].mean())

    def cost(i, target):
        """How well palette color i continues the ramp: same hue family and colorfulness, near the next
        value step. None = it belongs to another ramp."""
        L, C, h = (float(v) for v in plch[i])
        if fam is None or ramp_c <= 0.04:          # a neutral ramp continues with neutrals
            if C > 0.07:
                return None
            hue_cost = C / 0.07
        else:
            if C <= 0.035:                         # a grey under a colored material reads as a second ramp
                return None
            dh = abs(hue_delta(fam, h))
            if dh > _HUE_BREAK:
                return None
            hue_cost = dh / 35.0 + abs(C - ramp_c) / max(ramp_c, 0.05)
        return hue_cost + abs(L - target) / 0.12

    for _ in range(2):
        if n_values(ramp_cols) >= 3:
            break
        Ls = [float(oklch(np.array(c, float))[0]) for c in ramp_cols]
        best = None
        for end in ("dark", "light"):
            edge = min(Ls) if end == "dark" else max(Ls)
            target = edge - 0.14 if end == "dark" else edge + 0.14
            for i in range(len(pal)):
                L = float(plch[i, 0])
                if (end == "dark" and L > edge - _MIN_STEP) or (end == "light" and L < edge + _MIN_STEP):
                    continue
                c = cost(i, target)
                if c is not None and (best is None or c < best[0]):
                    best = (c, i)
        if best is None:
            break
        ramp_cols.append(pal[best[1]])
        ramp_cols.sort(key=lambda c: float(oklch(np.array(c, float))[0]))
    return _spread5(ramp_cols)


def _spread5(cols) -> list[tuple[int, int, int]]:
    """Resample a dark -> light list to the drafts' 5 tones, keeping the middle on the middle."""
    from .ramps import _resample

    return [tuple(int(v) for v in c) for c in _resample(list(cols), 5)]


def _break_checkers(im: Image.Image) -> Image.Image:
    """No 2x2 checkerboard anywhere (P3): in each two-color checker block the top-right pixel takes the
    top-left pixel's color (a 1px change on a staircase between two tones)."""
    a = np.array(im)
    k = (a[..., 0].astype(np.int64) << 16) | (a[..., 1].astype(np.int64) << 8) | a[..., 2]
    k = np.where(a[..., 3] >= 128, k, -1)
    for _ in range(8):
        p, q, r, s = k[:-1, :-1], k[:-1, 1:], k[1:, :-1], k[1:, 1:]
        chk = (p >= 0) & (q >= 0) & (r >= 0) & (s >= 0) & (p == s) & (q == r) & (p != q)
        if not chk.any():
            break
        ys, xs = np.nonzero(chk)
        for y, x in zip(ys, xs):
            if k[y, x] != k[y + 1, x + 1] or k[y, x + 1] != k[y + 1, x] or k[y, x] == k[y, x + 1]:
                continue   # an earlier fix in this pass already broke it
            k[y, x + 1] = k[y, x]
            a[y, x + 1, :3] = a[y, x, :3]
    return Image.fromarray(a, "RGBA")


def _ramp_from_palette(palette_path: str | None) -> tuple[tuple[int, int, int, int], ...]:
    """Mode 8 1.0 helper kept for callers: (shadow, base, accent, highlight) of the cloth ramp."""
    r = draft_ramps(palette_path)["cloth"]
    return tuple((*c, 255) for c in (r[1], r[2], r[3], r[4]))


# --------------------------------------------------------------------------------------------
# Blockout engine
# --------------------------------------------------------------------------------------------

_LIGHT = np.array([-1.0, -1.25, 1.35])
_LIGHT = _LIGHT / np.linalg.norm(_LIGHT)   # from the top-left, toward the viewer
_T_SHADOW, _T_LIGHT, _T_SPEC = 0.38, 0.80, 0.965


@dataclass
class _Prim:
    kind: str            # "ell" | "cap" | "poly"
    geom: tuple
    role: str
    shade: str           # "sphere" | "cyl" | "bevel" | "flat"
    group: int
    bias: int = 0        # tone offset (-1: far limbs, recesses)
    normal: tuple = (0.0, 0.0, 1.0)
    bevel: float = 2.0
    keep: bool = False   # never smoothed away (eyes, slits)
    tone: int | None = None
    flat: float = 0.8    # < 1 flattens the curvature of round solids
    bone: str | None = None   # skeleton bone the shape rides on (posing, :mod:`mode8.keyframes`)
    rot: float = 0.0     # ellipse rotation (radians, clockwise on screen)

    def eval(self, X, Y, sx, sy):
        s = (sx + sy) / 2.0
        if self.kind == "ell":
            cx, cy, rx, ry = self.geom
            cx, cy = cx * sx, cy * sy
            rx, ry = max(rx * sx, 0.55), max(ry * sy, 0.55)
            if self.rot:
                c, sn = math.cos(self.rot), math.sin(self.rot)
                dx, dy = X - cx, Y - cy
                u, v = (c * dx + sn * dy) / rx, (-sn * dx + c * dy) / ry
            else:
                u, v = (X - cx) / rx, (Y - cy) / ry
            r2 = u * u + v * v
            mask = r2 <= 1.0
            if self.rot:
                u, v = c * u - sn * v, sn * u + c * v
            nx, ny, nz = u, v, np.sqrt(np.clip(1 - r2, 0, 1))
        elif self.kind == "cap":
            x0, y0, x1, y1, r0, r1 = self.geom
            ax, ay, bx, by = x0 * sx, y0 * sy, x1 * sx, y1 * sy
            r0, r1 = max(r0 * s, 0.6), max(r1 * s, 0.6)
            dx, dy = bx - ax, by - ay
            ll = dx * dx + dy * dy
            t = np.zeros_like(X) if ll < 1e-9 else np.clip(((X - ax) * dx + (Y - ay) * dy) / ll, 0, 1)
            r = r0 + (r1 - r0) * t
            ox, oy = X - (ax + t * dx), Y - (ay + t * dy)
            mask = ox * ox + oy * oy <= r * r
            nx, ny = ox / r, oy / r
            nz = np.sqrt(np.clip(1 - nx * nx - ny * ny, 0, 1))
        else:
            pts = [(px * sx, py * sy) for px, py in self.geom]
            mask = _poly_inside(pts, X, Y)
            if self.shade == "bevel":
                d, qx, qy = _poly_edge_dist(pts, X, Y)
                b = max(self.bevel * s, 0.8)
                tilt = np.clip(1 - d / b, 0, 1) * 0.88
                ox, oy = qx - X, qy - Y
                ln = np.sqrt(ox * ox + oy * oy) + 1e-9
                nx = self.normal[0] + ox / ln * tilt
                ny = self.normal[1] + oy / ln * tilt
                nz = np.sqrt(np.clip(1 - tilt * tilt, 0, 1)) * self.normal[2]
            else:
                nx = np.full_like(X, self.normal[0])
                ny = np.full_like(X, self.normal[1])
                nz = np.full_like(X, self.normal[2])
        if self.shade == "flat" and self.kind != "poly":
            nx, ny, nz = (np.full_like(X, c) for c in self.normal)
        elif self.flat != 1.0 and self.shade != "flat":
            nx, ny = nx * self.flat, ny * self.flat
        n = np.stack([nx, ny, nz], -1)
        return mask, n / (np.linalg.norm(n, axis=-1, keepdims=True) + 1e-9)


def _poly_inside(pts, X, Y):
    inside = np.zeros(X.shape, bool)
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        if y0 == y1:
            continue
        cond = (y0 > Y) != (y1 > Y)
        inside ^= cond & (X < x0 + (Y - y0) * (x1 - x0) / (y1 - y0))
    return inside


def _poly_edge_dist(pts, X, Y):
    best = np.full(X.shape, np.inf)
    bqx = np.zeros_like(X)
    bqy = np.zeros_like(X)
    n = len(pts)
    for i in range(n):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % n]
        dx, dy = bx - ax, by - ay
        ll = dx * dx + dy * dy
        t = np.clip(((X - ax) * dx + (Y - ay) * dy) / ll, 0, 1) if ll > 0 else np.zeros_like(X)
        qx, qy = ax + t * dx, ay + t * dy
        d = np.hypot(X - qx, Y - qy)
        m = d < best
        best = np.where(m, d, best)
        bqx = np.where(m, qx, bqx)
        bqy = np.where(m, qy, bqy)
    return best, bqx, bqy


class _Fig:
    """A blockout in design coordinates (the archetype's default canvas). Later shapes are in front.

    A figure may carry a skeleton: :meth:`joint` declares a bone (parent, pivot, optional tip) and
    :meth:`bone` tags the shapes that follow with it, so :mod:`mode8.keyframes` can pose the drawing.
    """

    def __init__(self, w: int, h: int, ground: bool = True, facing: int = 1):
        self.w, self.h, self.ground = w, h, ground
        self.prims: list[_Prim] = []
        self.g = 0
        self.merged: dict[int, float] = {}
        self.joints: dict[str, tuple] = {}   # bone -> (parent, pivot, tip)
        self.cur_bone: str | None = None
        self.facing = facing                 # +1 drawn facing right, -1 facing left (forward = facing)

    def joint(self, name: str, parent: str | None, pivot, tip=None) -> "_Fig":
        self.joints[name] = (parent, tuple(pivot), None if tip is None else tuple(tip))
        return self

    def bone(self, name: str | None) -> "_Fig":
        """Tag the shapes drawn from now on with bone `name`."""
        self.cur_bone = name
        return self

    def _add(self, prim: "_Prim") -> "_Fig":
        if prim.bone is None:
            prim.bone = self.cur_bone
        self.prims.append(prim)
        return self

    def part(self, merge: float | None = None) -> "_Fig":
        """Start a new part (contact lines are drawn only between parts). `merge=b` shades the whole
        part as one mass with a bevel of width b instead of per shape."""
        self.g += 1
        if merge:
            self.merged[self.g] = merge
        return self

    def ell(self, cx, cy, rx, ry, role, shade="sphere", **kw):
        return self._add(_Prim("ell", (cx, cy, rx, ry), role, shade, self.g, **kw))

    def cap(self, x0, y0, x1, y1, r0, r1=None, role="cloth", shade="cyl", **kw):
        return self._add(_Prim("cap", (x0, y0, x1, y1, r0, r0 if r1 is None else r1), role, shade, self.g, **kw))

    def chain(self, pts, r0, r1=None, role="cloth", **kw):
        r1 = r0 if r1 is None else r1
        n = len(pts) - 1
        for i in range(n):
            self.cap(*pts[i], *pts[i + 1], r0 + (r1 - r0) * i / n, r0 + (r1 - r0) * (i + 1) / n, role=role, **kw)
        return self

    def poly(self, pts, role, shade="bevel", **kw):
        return self._add(_Prim("poly", tuple(pts), role, shade, self.g, **kw))

    def rect(self, x0, y0, x1, y1, role, shade="bevel", **kw):
        return self.poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], role, shade, **kw)


def _shift(a, dx, dy, fill):
    """`a` sampled at (x + dx, y + dy); out-of-range samples are `fill`."""
    out = np.full_like(a, fill)
    h, w = a.shape
    ys0, ys1 = max(0, -dy), h - max(0, dy)
    xs0, xs1 = max(0, -dx), w - max(0, dx)
    if ys1 > ys0 and xs1 > xs0:
        out[ys0:ys1, xs0:xs1] = a[ys0 + dy:ys1 + dy, xs0 + dx:xs1 + dx]
    return out


def _mass_normals(mask: np.ndarray, b: float) -> np.ndarray:
    """Bevel normals for a whole mask: direction to the nearest outside pixel, tilted near the edge."""
    H, W = mask.shape
    N = np.zeros((H, W, 3))
    N[..., 2] = 1.0
    k = max(1, int(math.ceil(math.sqrt(mask.sum() / 30000.0))))   # bound the brute-force cost
    m = mask[::k, ::k] if k > 1 else mask
    pad = np.pad(m, 1)
    touch = np.zeros_like(pad)
    touch[:-1] |= pad[1:]
    touch[1:] |= pad[:-1]
    touch[:, :-1] |= pad[:, 1:]
    touch[:, 1:] |= pad[:, :-1]
    oy, ox = np.nonzero(~pad & touch)
    iy, ix = np.nonzero(m)
    if len(iy) == 0 or len(oy) == 0:
        return N
    oy = oy - 1.0
    ox = ox - 1.0
    vx = np.zeros(len(iy))
    vy = np.zeros(len(iy))
    dd = np.zeros(len(iy))
    for a in range(0, len(iy), 1024):
        yy, xx = iy[a:a + 1024], ix[a:a + 1024]
        d2 = (oy[None] - yy[:, None]) ** 2 + (ox[None] - xx[:, None]) ** 2
        j = d2.argmin(1)
        vx[a:a + 1024] = ox[j] - xx
        vy[a:a + 1024] = oy[j] - yy
        dd[a:a + 1024] = np.sqrt(d2[np.arange(len(j)), j]) - 0.5
    ln = np.hypot(vx, vy) + 1e-9
    h2, w2 = m.shape
    VX = np.zeros((h2, w2))
    VY = np.zeros((h2, w2))
    D = np.zeros((h2, w2))
    VX[iy, ix] = vx / ln
    VY[iy, ix] = vy / ln
    D[iy, ix] = dd * k
    mf = np.pad(m.astype(float), 1)
    for _ in range(2):  # smooth the direction field inside the mask
        ax = np.zeros((h2, w2))
        ay = np.zeros((h2, w2))
        px, py = np.pad(VX, 1), np.pad(VY, 1)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                wgt = mf[1 + dy:1 + dy + h2, 1 + dx:1 + dx + w2]
                ax += px[1 + dy:1 + dy + h2, 1 + dx:1 + dx + w2] * wgt
                ay += py[1 + dy:1 + dy + h2, 1 + dx:1 + dx + w2] * wgt
        ln2 = np.hypot(ax, ay) + 1e-9
        VX = np.where(m, ax / ln2, 0)
        VY = np.where(m, ay / ln2, 0)
    if k > 1:
        VX = np.repeat(np.repeat(VX, k, 0), k, 1)[:H, :W]
        VY = np.repeat(np.repeat(VY, k, 0), k, 1)[:H, :W]
        D = np.repeat(np.repeat(D, k, 0), k, 1)[:H, :W]
    t = np.sin(np.clip(1 - D / max(b, 1.0), 0, 1) * np.pi / 2) * 0.9
    N[..., 0] = VX * t
    N[..., 1] = VY * t
    N[..., 2] = np.sqrt(np.clip(1 - t * t, 0, 1))
    return N


def _smooth(tone, idx, opaque, keep):
    """Mode filter inside each shape: a pixel with at most one same-tone neighbour (of 8, same shape)
    takes the majority tone of its shape neighbours."""
    H, W = tone.shape
    pad_t = np.pad(tone, 1, constant_values=-9)
    pad_i = np.pad(idx, 1, constant_values=-2)
    counts = np.zeros((5, H, W), int)
    same = np.zeros((H, W), int)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx == 0 and dy == 0:
                continue
            nt = pad_t[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
            sp = pad_i[1 + dy:1 + dy + H, 1 + dx:1 + dx + W] == idx
            same += sp
            for t in range(5):
                counts[t] += sp & (nt == t)
    own = np.take_along_axis(counts, np.clip(tone, 0, 4)[None], 0)[0]
    change = opaque & ~keep & (own <= 1) & (counts.max(0) >= 4) & (same >= 6)
    return np.where(change, counts.argmax(0), tone)


def _round_bands(tone, grp, sel, passes: int = 2):
    """Majority filter on the light bands of merged masses (a wolf's back, a beast's flank): a pixel
    takes the tone held by at least 5 of the 9 pixels of its 3x3 block in the same mass, so band edges
    follow the form in smooth steps instead of ragged notches."""
    H, W = tone.shape
    for _ in range(passes):
        pt = np.pad(tone, 1, constant_values=-9)
        pg = np.pad(grp, 1, constant_values=-2)
        counts = np.zeros((5, H, W), int)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                same = pg[1 + dy:1 + dy + H, 1 + dx:1 + dx + W] == grp
                nt = pt[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
                for t in range(5):
                    counts[t] += same & (nt == t)
        best = counts.argmax(0)
        change = sel & (counts.max(0) >= 5) & (best != tone)
        if not change.any():
            break
        tone = np.where(change, best, tone)
    return tone


def _clean(tone, roles, opaque, keep, min_size):
    """Merge tone islands smaller than `min_size` (4-connected, same role) into the neighbouring
    tone they touch most, so no color appears as a stray speck (P2)."""
    H, W = tone.shape
    tone = tone.copy()
    seen = np.zeros((H, W), bool)
    for y in range(H):
        for x in range(W):
            if seen[y, x] or not opaque[y, x] or keep[y, x]:
                continue
            t, r = tone[y, x], roles[y, x]
            comp = [(y, x)]
            seen[y, x] = True
            k = 0
            while k < len(comp) and len(comp) < min_size:
                cy, cx = comp[k]
                k += 1
                for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                    if 0 <= ny < H and 0 <= nx < W and not seen[ny, nx] and opaque[ny, nx] \
                            and tone[ny, nx] == t and roles[ny, nx] == r:
                        seen[ny, nx] = True
                        comp.append((ny, nx))
            if len(comp) >= min_size:
                continue
            cnt: dict[int, int] = {}
            cs = set(comp)
            for cy, cx in comp:
                for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                    if 0 <= ny < H and 0 <= nx < W and opaque[ny, nx] and (ny, nx) not in cs \
                            and roles[ny, nx] == r and tone[ny, nx] != t:
                        cnt[int(tone[ny, nx])] = cnt.get(int(tone[ny, nx]), 0) + 1
            if cnt:
                nt = max(cnt, key=lambda q: (cnt[q], -abs(q - t)))
                for cy, cx in comp:
                    tone[cy, cx] = nt
    return tone


def _deorphan(tone, roles, opaque, keep):
    """A pixel whose (role, tone) none of its 8 neighbours shares takes the most common tone of its
    same-role neighbours (P2: no isolated single pixels). Detail pixels (`keep`) stay."""
    H, W = tone.shape
    key = np.where(opaque, roles * 8 + tone, -1)
    pad_k = np.pad(key, 1, constant_values=-1)
    pad_r = np.pad(np.where(opaque, roles, -1), 1, constant_values=-1)
    pad_t = np.pad(tone, 1, constant_values=-1)
    same = np.zeros((H, W), int)
    counts = np.zeros((5, H, W), int)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx or dy:
                same += pad_k[1 + dy:1 + dy + H, 1 + dx:1 + dx + W] == key
                sr = pad_r[1 + dy:1 + dy + H, 1 + dx:1 + dx + W] == roles
                nt = pad_t[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
                for t in range(5):
                    counts[t] += sr & (nt == t)
    fix = opaque & ~keep & (same == 0) & (counts.max(0) > 0)
    return np.where(fix, counts.argmax(0), tone)


def _rasterize(fig: _Fig, W: int, H: int) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """Render a blockout to (role index map, tone map, role names); role index -1 is transparent."""
    sx, sy = W / fig.w, H / fig.h
    s = (sx + sy) / 2
    X, Y = np.meshgrid(np.arange(W) + 0.5, np.arange(H) + 0.5)
    prims = fig.prims
    idx = np.full((H, W), -1, int)
    N = np.zeros((H, W, 3))
    masks = []
    for i, p in enumerate(prims):
        m, n = p.eval(X, Y, sx, sy)
        masks.append(m)
        idx[m] = i
        N[m] = n[m]
    for g, b in fig.merged.items():
        members = [i for i, p in enumerate(prims) if p.group == g and p.shade != "flat"]
        if not members:
            continue
        cover = np.zeros((H, W), bool)
        for i in members:
            cover |= masks[i]
        gm = np.isin(idx, members)
        if gm.any():   # the mass's form, plus some of each shape's own volume
            blend = 0.65 * _mass_normals(cover, b * s)[gm] + 0.35 * N[gm]
            N[gm] = blend / (np.linalg.norm(blend, axis=-1, keepdims=True) + 1e-9)
    opaque = idx >= 0
    opaque[0, :] = opaque[-1, :] = False
    opaque[:, 0] = opaque[:, -1] = False
    idx[~opaque] = -1

    def per(attr, default):
        return np.array([attr(p) for p in prims] + [default])[idx]

    grp = per(lambda p: p.group, -1)
    v = N @ _LIGHT
    if fig.merged:   # soften the lighting of merged masses so their light bands have clean edges
        mg = np.isin(grp, list(fig.merged))
        acc = np.zeros((H, W))
        cnt = np.zeros((H, W))
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                same = (_shift(grp, dx, dy, -2) == grp) & mg
                acc += np.where(same, _shift(v, dx, dy, 0.0), 0.0)
                cnt += same
        v = np.where(mg & (cnt > 0), acc / np.maximum(cnt, 1), v)
    v = np.round(v, 4)
    tone = np.ones((H, W), int)
    tone[v >= _T_SHADOW] = 2
    tone[v >= _T_LIGHT] = 3
    tone[(v >= _T_SPEC) & per(lambda p: p.role in SPECULAR_ROLES, False)] = 4
    tone = tone + per(lambda p: p.bias, 0)
    fixed = per(lambda p: -1 if p.tone is None else p.tone, -1)
    keep = per(lambda p: p.keep, False)

    # contact line on the part behind, plus a cast shadow down-right of a part in front
    line = np.zeros((H, W), bool)
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        ni, ng = _shift(idx, dx, dy, -1), _shift(grp, dx, dy, -1)
        line |= (ni > idx) & (ni >= 0) & opaque & (ng != grp)
    if min(W, H) >= 40:
        offsets = ((-1, -1), (0, -1), (-1, 0)) + (((-2, -2), (-1, -2), (-2, -1)) if s >= 1.5 else ())
        shadow = np.zeros((H, W), bool)
        for dx, dy in offsets:
            ni, ng = _shift(idx, dx, dy, -1), _shift(grp, dx, dy, -1)
            shadow |= (ni > idx) & (ni >= 0) & opaque & (ng != grp)
        tone = np.where(shadow & ~line, tone - 1, tone)
        tone = np.where(line, 0, tone)
    else:
        tone = np.where(line, tone - 1, tone)
    tone = np.clip(np.where(fixed >= 0, fixed, tone), 0, 4)
    tone = _smooth(tone, idx, opaque, keep)
    if fig.merged:
        tone = _round_bands(tone, grp, np.isin(grp, list(fig.merged)) & opaque & ~keep)
    role_names = sorted({p.role for p in prims})
    role_idx = np.array([role_names.index(p.role) for p in prims] + [-1])[idx]
    if W * H <= 160_000:
        tone = _clean(tone, role_idx, opaque, keep, min_size=4 if s >= 0.9 else 2)
    tone = _deorphan(tone, role_idx, opaque, keep)
    if fig.ground:
        rows = np.nonzero(opaque.any(axis=1))[0]
        if len(rows) and rows[-1] < H - 2:
            dy = (H - 2) - int(rows[-1])
            role_idx = np.concatenate([np.full((dy, W), -1), role_idx[:H - dy]], 0)
            tone = np.concatenate([np.zeros((dy, W), int), tone[:H - dy]], 0)
    return role_idx, tone, role_names


def _colorize(role_idx, tone, role_names, ramps) -> Image.Image:
    H, W = tone.shape
    rgba = np.zeros((H, W, 4), np.uint8)
    for r, name in enumerate(role_names):
        ramp = ramps[name]
        for t in range(5):
            m = (role_idx == r) & (tone == t)
            if m.any():
                rgba[m, :3] = ramp[t]
                rgba[m, 3] = 255
    return Image.fromarray(rgba, "RGBA")


# --------------------------------------------------------------------------------------------
# The drawings (design coordinates = default canvas; side views face their canonical direction)
# --------------------------------------------------------------------------------------------

def _humanoid_joints(f, hip, neck, legs, arm_w, weapon, arm_o=None, cape=None, plume=None):
    """Skeleton of a side-view biped (canonical facing right). `legs` = ((hip_f, knee_f, ankle_f),
    (hip_n, knee_n, ankle_n)) far then near; `arm_w` = (shoulder, hand) of the weapon arm; `weapon` =
    the weapon's tip (it pivots on the hand)."""
    f.joint("root", None, hip)
    f.joint("torso", "root", hip, tip=neck)
    f.joint("head", "torso", neck)
    for side, (h, k, a) in zip("fn", legs):
        f.joint(f"thigh_{side}", "root", h, tip=k)
        f.joint(f"shin_{side}", f"thigh_{side}", k, tip=a)
        f.joint(f"foot_{side}", f"shin_{side}", a)
    f.joint("arm_w", "torso", arm_w[0], tip=arm_w[1])
    f.joint("weapon", "arm_w", arm_w[1], tip=weapon)
    if arm_o is not None:
        f.joint("arm_o", "torso", arm_o[0], tip=arm_o[1])
    if cape is not None:
        f.joint("cape", "torso", cape[0], tip=cape[1])
    if plume is not None:
        f.joint("plume", "head", plume[0], tip=plume[1])


def _draw_knight():
    f = _Fig(64, 72)
    _humanoid_joints(f, hip=(32, 47), neck=(32.5, 21),
                     legs=(((29, 47), (26.5, 57), (25, 66)), ((35, 47), (39, 57), (41, 66))),
                     arm_w=((38, 26), (45.5, 34)), weapon=(60.8, 6.9), arm_o=((26, 25.5), (33, 45)),
                     cape=((27.5, 21), (20, 59)), plume=((31, 4.5), (16.5, 11)))
    # flowing cape behind (distinct cloth color + drape folds so it never reads as a second shield)
    f.bone("cape").part()
    f.poly([(23, 21), (32, 21), (29, 40), (26.5, 56.5), (21.5, 59.5), (15.5, 58.0), (11.5, 55.5), (15.5, 40)],
           "cloth", bevel=4.5, bias=-1, normal=(0.05, 0, 1))
    f.cap(22.5, 29, 17.0, 56.5, 1.3, 1.7, role="cloth", bias=-2)
    f.cap(25.0, 31, 21.8, 57.0, 1.1, 1.4, role="cloth", bias=0)
    # far arm with sword (behind the shield), blade raised forward
    f.bone("arm_w").part()
    f.cap(38, 26, 44, 33, 3.0, 2.7, role="metal", bias=-1)
    f.bone("weapon").part()
    f.cap(44.5, 37.5, 47.5, 31.5, 1.0, role="leather")
    f.cap(42.5, 30, 50.5, 34.5, 1.05, role="brass")
    f.poly([(46.8, 30.6), (48.9, 28.6), (60.2, 6.2), (61.4, 7.6), (50.4, 32.2)], "metal", bevel=1.6)
    f.ell(45.5, 34, 2.8, 2.8, "metal")
    # back leg (far, darker)
    f.part()
    f.bone("thigh_f").cap(29, 47, 26.5, 57, 3.7, 3.3, role="metal", bias=-1)
    f.bone("shin_f").cap(26.5, 57, 25, 66, 3.2, 2.9, role="metal", bias=-1)
    f.bone("foot_f").poly([(20.5, 64), (28.5, 64), (29.5, 70.5), (18.5, 70.5), (18.5, 67)], "metal", bevel=1.5, bias=-1)
    # front leg (near)
    f.part()
    f.bone("thigh_n").cap(35, 47, 39, 57, 3.9, 3.4, role="metal")
    f.bone("shin_n").ell(39, 57, 3.4, 3.0, "metal")
    f.cap(39, 57, 41, 66, 3.2, 2.9, role="metal")
    f.bone("foot_n").poly([(37, 64), (45, 64), (48.5, 67), (48.5, 70.5), (37, 70.5)], "metal", bevel=1.5)
    # torso: breastplate, surcoat skirt, belt
    f.bone("torso").part()
    f.ell(32.5, 30, 8.8, 10, "metal", flat=0.7)
    f.poly([(25, 37), (40, 37), (42.5, 51), (23.5, 51)], "cloth", bevel=3)
    f.rect(24.2, 37.5, 41, 40.5, "leather", bevel=1.2)
    # head: gorget + great helm + a visor slit that reads at 1x (dark slit, lit brow above it)
    f.bone("head").part()
    f.cap(32, 19, 33, 23, 4.3, role="metal")
    f.ell(33, 12, 7.6, 8.6, "metal", flat=0.75)
    f.cap(35.4, 10.2, 40.4, 10.2, 0.6, role="metal", tone=4, keep=True)
    f.cap(35.4, 12.2, 40.8, 12.2, 0.95, role="ink", tone=0, keep=True)
    f.cap(37.6, 15.4, 39.8, 15.4, 0.55, role="ink", tone=1, keep=True)
    # plume crest
    f.bone("plume").part()
    f.chain([(32, 4.5), (26, 3.2), (20.5, 5.8), (16.5, 11)], 2.5, 1.3, role="cloth2")
    # near arm pauldron + kite shield over the torso
    f.bone("arm_o").part()
    f.ell(26, 25.5, 5.4, 4.6, "metal")
    f.part()
    f.poly([(25, 26), (41, 26), (41, 39), (33, 53), (25, 39)], "metal", bevel=1.5, normal=(0.1, 0, 1))
    f.poly([(26.8, 27.8), (39.2, 27.8), (39.2, 38.5), (33, 49.6), (26.8, 38.5)], "cloth2", bevel=3.2, normal=(0.1, 0, 1))
    f.rect(31.6, 29.5, 34.4, 46, "brass", bevel=1)
    f.rect(28.5, 33.2, 37.5, 35.8, "brass", bevel=1)
    return f


def _draw_humanoid():
    """Hooded wanderer with a staff, 64x72, facing right."""
    f = _Fig(64, 72)
    _humanoid_joints(f, hip=(32, 46), neck=(33, 21),
                     legs=(((29, 46), (25, 57), (22.5, 64)), ((35, 46), (39.5, 56), (41.5, 63.5))),
                     arm_w=((29, 26), (44.6, 37.8)), weapon=(46.5, 7), cape=((30, 21), (16, 62)))
    f.bone("cape").part().poly([(25, 20), (35, 22), (32, 42), (30, 60), (22, 63), (14, 61), (12, 54), (18, 36)], "cloth", bevel=4, bias=-1)
    f.part()
    f.bone("thigh_f").cap(29, 46, 25, 57, 3.4, 3.1, role="cloth2", bias=-1)
    f.bone("shin_f").cap(25, 57, 22.5, 64, 3.0, 2.7, role="cloth2", bias=-1)
    f.bone("foot_f").poly([(17.5, 62.5), (25.5, 62.5), (26.5, 70.5), (15.5, 70.5), (15.5, 67)], "leather", bevel=1.5, bias=-1)
    f.part()
    f.bone("thigh_n").cap(35, 46, 39.5, 56, 3.6, 3.2, role="cloth2")
    f.bone("shin_n").cap(39.5, 56, 41.5, 63.5, 3.1, 2.8, role="cloth2")
    f.bone("foot_n").poly([(37.5, 62), (45, 62), (48.5, 66.5), (48.5, 70.5), (37.5, 70.5)], "leather", bevel=1.5)
    f.bone("torso").part()
    f.poly([(26, 22), (39, 22), (41, 37), (42.5, 48), (24, 48), (25, 36)], "cloth2", bevel=3.5)
    f.rect(24.6, 37, 41.4, 40, "leather", bevel=1.2)
    f.part()
    f.poly([(23.5, 19), (37, 19.5), (39.5, 27), (31, 33), (24, 30)], "cloth", bevel=3)
    f.bone("head").part()
    f.poly([(25, 9), (28, 4), (34, 2.5), (40, 4.5), (42.5, 9), (42, 17), (37, 21), (27, 21), (24, 16)], "cloth", bevel=3.5)
    f.poly([(34.5, 8), (40.5, 7.5), (42.3, 11), (41.8, 16.5), (38.5, 19.5), (34.5, 18)], "skin", bevel=2, normal=(0.25, 0, 1))
    f.cap(38.6, 10.8, 38.6, 12.4, 0.65, role="ink", tone=0, keep=True)
    f.cap(39.2, 16.2, 41.2, 16.0, 0.55, role="skin", tone=0, keep=True)
    f.bone("weapon").part()
    f.cap(46.5, 7, 43.4, 68.4, 1.25, role="wood")   # held just off the ground
    f.ell(46.6, 6.5, 2.8, 3.4, "gem")
    f.bone("arm_w").part()
    f.cap(29, 26, 33, 34, 3.0, 2.8, role="cloth")
    f.cap(33, 34, 42.5, 37.5, 2.8, 2.5, role="cloth")
    f.ell(44.6, 37.8, 2.5, 2.5, "skin")
    return f


def _draw_adventurer():
    """Uncloaked adventurer, short sword held low behind, 64x72, facing right."""
    f = _Fig(64, 72)
    _humanoid_joints(f, hip=(32.5, 46), neck=(33, 20.5),
                     legs=(((29.5, 46), (27.5, 57), (26.5, 64)), ((35.5, 46), (37.5, 57), (38.5, 64))),
                     arm_w=((28, 25.5), (26.3, 41)), weapon=(11, 59.3), arm_o=((37.5, 24.5), (42.6, 41)))
    # sword held back-low (behind the legs)
    f.bone("weapon").part()
    f.poly([(25.0, 42.6), (27.0, 44.6), (12.2, 59.6), (10.6, 59.0), (11.0, 57.4)], "metal", bevel=1.5)
    f.cap(24.0, 41.0, 29.0, 46.0, 1.0, role="brass")
    # far arm (in front edge of the torso, darker)
    f.bone("arm_o").part()
    f.cap(37.5, 24.5, 41, 33, 2.9, 2.7, role="cloth", bias=-1)
    f.cap(41, 33, 42.5, 40, 2.4, 2.2, role="skin", bias=-1)
    f.ell(42.6, 41, 2.4, 2.4, "skin", bias=-1)
    # back leg
    f.part()
    f.bone("thigh_f").cap(29.5, 46, 27.5, 57, 3.5, 3.1, role="cloth2", bias=-1)
    f.bone("shin_f").cap(27.5, 57, 26.5, 64, 3.0, 2.8, role="cloth2", bias=-1)
    f.bone("foot_f").poly([(22.5, 62), (30, 62), (31, 70.5), (20.5, 70.5), (20.5, 66.5)], "leather", bevel=1.5, bias=-1)
    # front leg
    f.part()
    f.bone("thigh_n").cap(35.5, 46, 37.5, 57, 3.6, 3.2, role="cloth2")
    f.bone("shin_n").cap(37.5, 57, 38.5, 64, 3.1, 2.9, role="cloth2")
    f.bone("foot_n").poly([(35, 62), (42, 62), (45.5, 66.5), (45.5, 70.5), (35, 70.5)], "leather", bevel=1.5)
    # torso: tunic, belt
    f.bone("torso").part()
    f.poly([(25.5, 22), (39, 22), (40.5, 37), (42, 47), (24, 47), (25, 37)], "cloth", bevel=3.5)
    f.rect(24.6, 37, 41, 40, "leather", bevel=1.2)
    f.rect(35, 37.4, 38, 39.6, "leather", shade="flat", tone=4, keep=True)
    # head: eye, brow and mouth marks that read at 1x
    f.bone("head").part()
    f.cap(33, 18, 33, 22.5, 2.8, role="skin")
    f.ell(32.3, 10.4, 8.2, 7.6, "hair", flat=0.7)
    f.poly([(32.5, 7), (40, 7), (42.3, 11), (41.8, 16.5), (38, 19.8), (32, 19), (31, 12)], "skin", bevel=2.2, normal=(0.2, 0, 1))
    f.poly([(29, 3.5), (38, 3.2), (42, 7.6), (36.5, 7.8), (33.5, 10.5), (29, 9)], "hair", bevel=2)
    f.ell(33.8, 13.2, 1.6, 2.2, "skin")
    f.cap(38.6, 11.0, 38.6, 12.6, 0.65, role="hair", tone=0, keep=True)
    f.cap(37.6, 9.4, 40.0, 9.2, 0.5, role="hair", tone=1, keep=True)
    f.cap(39.0, 16.4, 41.0, 16.2, 0.55, role="skin", tone=0, keep=True)
    # near arm holding the sword
    f.bone("arm_w").part()
    f.cap(28, 25.5, 25.5, 33.5, 3.0, 2.8, role="cloth")
    f.cap(25.5, 33.5, 25.5, 40, 2.5, 2.3, role="skin")
    f.ell(26, 41.2, 2.6, 2.6, "skin")
    f.bone("weapon").cap(27, 40.2, 29.2, 38.0, 1.1, role="leather")
    return f


def _quadruped_joints(f, root, head, tail, legs):
    """Skeleton of a side-view quadruped. `legs` = {name: (shoulder or hip, elbow or hock, paw)} for
    fn / ff (front near / far) and hn / hf (hind)."""
    f.joint("root", None, root)
    f.joint("torso", "root", root)
    f.joint("head", "torso", head[0], tip=head[1])
    f.joint("tail", "torso", tail[0], tip=tail[1])
    for leg, (a, b, c) in legs.items():
        f.joint(f"upper_{leg}", "root", a, tip=b)
        f.joint(f"lower_{leg}", f"upper_{leg}", b, tip=c)
        f.joint(f"paw_{leg}", f"lower_{leg}", c)


def _draw_quadruped():
    """Wolf, 80x56, facing left."""
    f = _Fig(80, 56, facing=-1)
    _quadruped_joints(f, root=(42, 30), head=((24, 27), (8, 19)), tail=((63, 25), (73.5, 41.5)),
                      legs={"ff": ((24, 36), (22, 45), (21, 52.6)), "fn": ((27.5, 37), (25.2, 46), (24.4, 52.6)),
                            "hf": ((57, 32), (61, 43), (58.5, 52.6)), "hn": ((61, 37), (64.6, 45.6), (62, 52.6))})
    # far legs
    f.part(merge=3)
    f.bone("upper_ff").cap(24, 36, 22, 45, 3.0, 2.5, role="fur", bias=-1)
    f.bone("lower_ff").cap(22, 45, 21, 52.6, 2.5, 2.2, role="fur", bias=-1)
    f.bone("paw_ff").ell(19.4, 53.5, 3.2, 2.0, "fur", bias=-1)
    f.part(merge=3)
    f.bone("upper_hf").cap(57, 32, 61, 43, 4.4, 2.8, role="fur", bias=-1)
    f.bone("lower_hf").cap(61, 43, 58.5, 52.6, 2.6, 2.2, role="fur", bias=-1)
    f.bone("paw_hf").ell(57, 53.5, 3.2, 2.0, "fur", bias=-1)
    # tail
    f.bone("tail").part(merge=4)
    f.chain([(63, 25), (70, 27.5), (73.5, 34), (73.5, 41.5)], 4.2, 2.4, role="fur")
    f.ell(73.6, 41.6, 2.4, 2.6, "bone")
    # body + near legs, shaded as one mass
    f.bone("torso").part(merge=7)
    f.cap(24, 26, 59, 25.5, 6.5, 6.5, role="fur")
    f.ell(44, 29.5, 19, 8.6, "fur")
    f.ell(27, 30, 10.5, 11.5, "fur")
    f.ell(59, 28.5, 8.6, 9.2, "fur")
    f.ell(21.5, 33.5, 4.6, 6.5, "bone")
    f.bone("head").cap(25, 27, 19, 20, 7.6, 6.0, role="fur")
    f.bone("upper_fn").cap(27.5, 37, 25.2, 46, 3.5, 2.7, role="fur")
    f.bone("lower_fn").cap(25.2, 46, 24.4, 52.6, 2.7, 2.3, role="fur")
    f.bone("paw_fn").ell(22.4, 53.5, 3.5, 2.0, "fur")
    f.bone("torso").ell(60, 32.5, 6.6, 8.0, "fur")
    f.bone("upper_hn").cap(61, 37, 64.6, 45.6, 3.8, 2.7, role="fur")
    f.bone("lower_hn").cap(64.6, 45.6, 62, 52.6, 2.7, 2.3, role="fur")
    f.bone("paw_hn").ell(60.2, 53.5, 3.5, 2.0, "fur")
    # head
    f.bone("head").part()
    f.poly([(11.6, 12), (12.6, 6.6), (16.4, 11.2)], "fur", bevel=1.5, bias=-1)
    f.part(merge=4)
    f.ell(15.8, 16.4, 7.8, 6.6, "fur")
    f.cap(10, 18.4, 3.8, 20.2, 3.6, 2.6, role="fur")
    f.poly([(14.4, 12), (17.2, 5.6), (20.6, 12.4)], "fur")
    f.part()
    f.cap(9.5, 21.4, 5.2, 22.2, 2.0, 1.5, role="bone", bias=-1)
    f.cap(9.2, 19.4, 5.0, 20.4, 1.7, 1.2, role="bone")
    f.ell(2.9, 19.2, 1.4, 1.2, "ink", tone=1, keep=True)
    f.cap(11.2, 14.9, 12.4, 14.9, 0.55, role="ink", tone=1, keep=True)
    return f


def _draw_boss():
    """Armored antlered beast, 144x144, facing left."""
    f = _Fig(144, 144, facing=-1)
    _quadruped_joints(f, root=(84, 84), head=((50, 76), (10, 69)), tail=((122, 76), (138, 100)),
                      legs={"ff": ((50, 100), (45, 120), (43, 136)), "hf": ((108, 96), (117, 115), (112, 136)),
                            "fn": ((58, 100), (54, 121), (52, 136)), "hn": ((113, 100), (123, 118), (119, 136))})
    # far antler
    f.bone("head").part()
    f.chain([(36, 50), (30, 36), (22, 25), (19, 12)], 3.0, 1.6, role="bone", bias=-1)
    f.chain([(28, 33), (16, 30), (8, 22)], 2.2, 1.3, role="bone", bias=-1)
    f.chain([(23, 26), (28, 14), (27, 5)], 2.0, 1.2, role="bone", bias=-1)
    # far legs
    f.part()
    f.bone("upper_ff").cap(50, 100, 45, 120, 7.0, 5.2, role="hide", bias=-1)
    f.bone("lower_ff").cap(45, 120, 43, 136, 5.2, 4.4, role="hide", bias=-1)
    f.bone("paw_ff").poly([(36, 134), (50, 134), (51, 142.5), (35, 142.5)], "leather", bevel=2, bias=-1)
    f.bone("upper_hf").cap(108, 96, 117, 115, 9.0, 5.6, role="hide", bias=-1)
    f.bone("lower_hf").cap(117, 115, 112, 136, 5.4, 4.4, role="hide", bias=-1)
    f.bone("paw_hf").poly([(105, 134), (119, 134), (120, 142.5), (104, 142.5)], "leather", bevel=2, bias=-1)
    # tail
    f.bone("tail").part(merge=5)
    f.chain([(122, 76), (131, 80), (137, 90), (138, 100)], 6.0, 3.2, role="hide")
    # body
    f.bone("torso").part(merge=14)
    f.ell(84, 84, 40, 21, "hide", flat=0.7)
    f.ell(54, 86, 19, 22, "hide", flat=0.7)
    f.ell(111, 82, 16, 20, "hide", flat=0.7)
    # armor: back plates + chest plate + straps
    f.part()
    f.poly([(44, 70), (60, 62), (82, 60), (84, 74), (62, 78), (48, 82)], "metal", bevel=4)
    f.part()
    f.poly([(80, 60), (104, 60), (124, 68), (122, 80), (104, 76), (82, 75)], "metal", bevel=4)
    f.part()
    f.rect(74, 74, 80, 104, "leather", bevel=1.6)
    # neck + head
    f.bone("head").part()
    f.cap(54, 78, 38, 62, 13.5, 10.5, role="hide")
    f.ell(33, 58, 13.5, 11.5, "hide", flat=0.75)
    f.cap(26, 62.5, 10, 69, 7.4, 5.2, role="hide")
    f.cap(24, 70, 12, 73, 4.6, 3.2, role="hide", bias=-1)
    f.poly([(22, 47), (40, 44), (46, 52), (36, 58), (24, 58)], "metal", bevel=3)
    f.ell(8.2, 68.4, 2.4, 2.0, "ink", tone=1, keep=True)
    f.ell(25, 59.5, 2.6, 1.6, "gem", tone=3, keep=True)
    f.chain([(16, 72), (13, 78), (16, 82)], 1.8, 1.0, role="bone")
    # near antler
    f.part()
    f.chain([(40, 48), (45, 34), (42, 20), (48, 6)], 3.4, 1.8, role="bone")
    f.chain([(44, 37), (56, 30), (64, 22)], 2.4, 1.4, role="bone")
    f.chain([(43, 23), (54, 17), (58, 8)], 2.2, 1.2, role="bone")
    f.chain([(43, 40), (33, 34), (30, 28)], 2.0, 1.2, role="bone")
    # near legs
    f.part()
    f.bone("upper_fn").cap(58, 100, 54, 121, 7.4, 5.6, role="hide")
    f.bone("lower_fn").cap(54, 121, 52, 136, 5.6, 4.6, role="hide")
    f.bone("paw_fn").poly([(45, 134), (59, 134), (60, 142.5), (44, 142.5)], "leather", bevel=2)
    f.part()
    f.bone("torso").ell(112, 92, 13, 15, "hide", flat=0.7)
    f.bone("upper_hn").cap(113, 100, 123, 118, 7.6, 5.4, role="hide")
    f.bone("lower_hn").cap(123, 118, 119, 136, 5.4, 4.6, role="hide")
    f.bone("paw_hn").poly([(112, 134), (126, 134), (127, 142.5), (111, 142.5)], "leather", bevel=2)
    return f


def _draw_flyer():
    """Bat, 48x48, facing the viewer, hovering: membrane wings on finger bones with a scalloped trailing
    edge, big ears, a furry round body."""
    f = _Fig(48, 48, ground=False)
    f.joint("root", None, (24, 26))
    f.joint("body", "root", (24, 26))
    f.joint("wing_l", "body", (18.5, 21.5), tip=(2.5, 15))
    f.joint("wing_r", "body", (29.5, 21.5), tip=(45.5, 15))
    for sgn, side in ((-1, "wing_l"), (1, "wing_r")):
        def X(x):
            return 24 + sgn * (24 - x)
        far = 0 if sgn < 0 else -1      # light from the top-left: the right wing sits a step darker
        f.bone(side).part()
        # membrane: shoulder -> wrist -> three finger tips with concave scallops between them -> flank
        mem = [(18.5, 20.5), (13, 15.5), (9, 11.5), (5.5, 12.4), (2.2, 15.2), (4.4, 17.0), (6.2, 19.6),
               (3.6, 24.4), (6.4, 24.6), (9.0, 25.4), (10.6, 30.4), (12.6, 28.4), (15.4, 27.8), (18.6, 30.0)]
        f.poly([(X(x), y) for x, y in mem], "leather", bevel=2.0, bias=far - 1)
        # arm and finger bones over the membrane
        f.chain([(X(18.5), 20.5), (X(13), 15.5), (X(9), 11.5)], 1.25, 1.0, role="leather", bias=far + 1)
        for tip in ((2.2, 15.2), (3.6, 24.4), (10.6, 30.4)):
            f.cap(X(9), 11.5, X(tip[0]), tip[1], 0.6, role="leather", bias=far)
        f.ell(X(9), 11.5, 1.4, 1.4, "bone", bias=0)
    f.bone("body").part()
    f.poly([(17.0, 21.0), (15.6, 9.0), (18.4, 11.2), (22.4, 17.4)], "hair", bevel=1.5)
    f.poly([(31.0, 21.0), (32.4, 9.0), (29.6, 11.2), (25.6, 17.4)], "hair", bevel=1.5, bias=-1)
    f.poly([(17.2, 12.6), (17.0, 17.6), (19.8, 18.4)], "hair", shade="flat", tone=1, keep=True)
    f.ell(24, 27, 8.0, 9.6, "hair", flat=0.7)
    f.ell(24, 31, 4.6, 4.4, "hair", bias=1, flat=0.4)
    f.ell(20.8, 24.2, 1.6, 1.8, "gem", tone=3, keep=True)
    f.ell(27.2, 24.2, 1.6, 1.8, "gem", tone=3, keep=True)
    f.cap(23.2, 26.6, 24.8, 26.6, 0.6, role="ink", tone=1, keep=True)
    f.poly([(21.0, 28.4), (23.2, 28.4), (22.1, 32.0)], "bone", shade="flat", tone=4, keep=True)
    f.poly([(24.8, 28.4), (27.0, 28.4), (25.9, 32.0)], "bone", shade="flat", tone=4, keep=True)
    f.part()
    f.cap(21, 35.5, 20, 39.5, 1.3, role="leather")
    f.cap(27, 35.5, 28, 39.5, 1.3, role="leather")
    return f


def _draw_shrine():
    """Stone shrine with a glowing gem, 48x80."""
    f = _Fig(48, 80)
    f.part()
    f.rect(5.5, 70, 42.5, 79, "stone", bevel=2.5)
    f.rect(9, 63, 39, 70.5, "stone", bevel=2.2)
    f.part()
    f.rect(11, 27, 37, 63.5, "stone", bevel=3)
    f.part()
    arch_pts = [(16, 58), (16, 41)] + [(24 + 8 * math.cos(math.radians(a)), 41 - 8 * math.sin(math.radians(a)))
                                        for a in range(170, 9, -20)] + [(32, 41), (32, 58)]
    f.poly(arch_pts, "stone", bevel=0.1, shade="flat", normal=(0.0, 0.0, 1.0), bias=-2)
    f.part()
    f.ell(24, 47, 4.6, 6.0, "gem")
    f.rect(19, 54, 29, 58.5, "brass", bevel=1.2)
    f.part()
    f.rect(6, 25, 42, 31, "wood", bevel=2.2)
    f.poly([(4.5, 26.5), (24, 9.5), (43.5, 26.5)], "roof", bevel=3)
    f.cap(24, 3.5, 24, 11.5, 1.3, role="brass")
    f.ell(24, 3.4, 2.4, 2.4, "brass")
    return f


def _draw_slime():
    """Slime blob, 48x40."""
    f = _Fig(48, 40)
    f.part()
    f.ell(24, 30, 21.5, 23, "slime", flat=0.9)
    f.ell(24, 37.5, 23, 3.5, "slime", flat=0.5, bias=-1)
    f.ell(14.5, 15, 3.2, 2.2, "slime", tone=4, keep=True)
    f.ell(19, 26, 1.9, 3.0, "ink", tone=1, keep=True)
    f.ell(29, 26, 1.9, 3.0, "ink", tone=1, keep=True)
    f.rect(17.5, 23.5, 19.5, 25.5, "bone", shade="flat", tone=4, keep=True)
    f.rect(27.5, 23.5, 29.5, 25.5, "bone", shade="flat", tone=4, keep=True)
    f.ell(24, 32.6, 2.6, 1.5, "ink", tone=3, keep=True)
    f.cap(22, 32.2, 26, 32.2, 0.55, role="ink", tone=1, keep=True)
    return f


def _draw_topdown():
    """3/4 top-down hero facing down, 48x48 (three heads tall)."""
    f = _Fig(48, 48)
    f.joint("root", None, (24, 36))
    f.joint("torso", "root", (24, 36), tip=(24, 24))
    f.joint("head", "torso", (24, 24))
    f.joint("arm_l", "torso", (14.5, 26), tip=(12.2, 35.6))
    f.joint("arm_r", "torso", (33.5, 26), tip=(35.8, 35.6))
    f.joint("weapon", "arm_l", (11.4, 34.2), tip=(2.4, 21.6))
    f.joint("leg_l", "root", (20, 36), tip=(20, 43))
    f.joint("leg_r", "root", (28, 36), tip=(28, 43))
    f.joint("foot_l", "leg_l", (20, 44.8))
    f.joint("foot_r", "leg_r", (28, 44.8))
    f.bone("weapon").part()   # sword raised at the side
    f.poly([(8.6, 33.8), (11.2, 31.8), (4.4, 22.6), (2.4, 21.6), (2.6, 23.8)], "metal", bevel=1.6)
    f.cap(7.4, 30.8, 12.6, 34.8, 1.0, role="brass")
    f.part()
    f.bone("leg_l").cap(20, 36, 20, 43, 3.1, 2.9, role="cloth2")
    f.bone("leg_r").cap(28, 36, 28, 43, 3.1, 2.9, role="cloth2")
    f.bone("foot_l").ell(20, 44.8, 3.4, 2.4, "leather")
    f.bone("foot_r").ell(28, 44.8, 3.4, 2.4, "leather")
    f.part()
    f.bone("arm_l").cap(14.5, 26, 12.5, 34, 2.8, 2.5, role="cloth")
    f.bone("arm_r").cap(33.5, 26, 35.5, 34, 2.8, 2.5, role="cloth")
    f.bone("arm_l").ell(12.2, 35.6, 2.5, 2.5, "skin")
    f.bone("arm_r").ell(35.8, 35.6, 2.5, 2.5, "skin")
    f.bone("torso").part()
    f.poly([(16, 24), (32, 24), (34, 37), (14, 37)], "cloth", bevel=3)
    f.rect(14.6, 32.5, 33.4, 35.2, "leather", bevel=1)
    f.bone("head").part()
    f.ell(24, 13, 11.2, 10.6, "hair", flat=0.7)
    f.ell(24, 16.5, 8.6, 7.6, "skin", flat=0.45)
    f.poly([(13.5, 13), (15.5, 6), (24, 3.6), (32.5, 6), (34.5, 13), (31, 10.5), (27.5, 13), (24, 10.6), (20.5, 13), (17, 10.5)],
           "hair", bevel=2)
    f.cap(20.4, 16.6, 20.4, 18.2, 0.6, role="ink", tone=1, keep=True)
    f.cap(27.6, 16.6, 27.6, 18.2, 0.6, role="ink", tone=1, keep=True)
    f.cap(23.0, 21.0, 25.0, 21.0, 0.5, role="skin", tone=0, keep=True)
    return f


def _draw_portrait():
    """Head-and-shoulders portrait, 96x96, 3/4 view facing right."""
    f = _Fig(96, 96, ground=False)
    f.part()
    f.poly([(3, 100), (6, 82), (18, 72), (36, 67.5), (60, 67.5), (78, 72), (90, 82), (93, 100)], "cloth", bevel=7)
    f.part()
    f.cap(47, 56, 47, 70, 7.6, role="skin", flat=0.5)
    f.part()
    f.ell(46, 36, 23, 24.5, "hair", flat=0.6)
    f.poly([(25, 40), (33, 44), (32, 62), (24, 58)], "hair", bevel=3)
    f.part()
    f.poly([(35.5, 30), (35, 44), (39, 53), (49, 61.5), (57, 58.5), (61.5, 53), (63.5, 48.5), (67.6, 46.4),
            (65.4, 41.5), (64.5, 34), (61, 20), (46, 16.5), (38, 21)], "skin", bevel=8, flat=0.6, normal=(0.12, 0, 1))
    f.ell(36.6, 43, 3.6, 5.2, "skin", flat=0.6)
    f.poly([(60.5, 46.5), (65.5, 47.4), (61.5, 48.6)], "skin", shade="flat", tone=1, keep=True)
    f.part()
    f.poly([(30, 33), (34, 17), (46, 12), (60, 13.5), (68.5, 24), (67, 31), (61, 25), (53, 27.5), (45, 24), (39, 30.5), (35.5, 38)],
           "hair", bevel=3.5)
    f.part()
    f.cap(43, 33.8, 49, 32.8, 0.9, role="hair", tone=1, keep=True)
    f.cap(56, 32.6, 62, 33.6, 0.9, role="hair", tone=1, keep=True)
    f.ell(46.8, 38.8, 1.7, 2.3, "ink", tone=1, keep=True)
    f.ell(59.2, 38.8, 1.7, 2.3, "ink", tone=1, keep=True)
    f.cap(54.5, 53.2, 59.5, 52.8, 0.7, role="skin", tone=1, keep=True)
    f.part()
    f.poly([(36, 67.5), (48, 80), (60, 67.5), (56, 66), (48, 74), (40, 66)], "cloth2", bevel=2)
    f.ell(48, 80, 3, 3, "brass")
    return f


def _iso_face(o, u, v, u0, u1, v0, v1):
    ox, oy = o
    def P(a, b):
        return (ox + u[0] * a + v[0] * b, oy + u[1] * a + v[1] * b)
    return [P(u0, v0), P(u1, v0), P(u1, v1), P(u0, v1)]


_N_TOP = (0.0, -1.0, 0.55)
_N_LEFT = (-0.75, 0.15, 0.62)
_N_RIGHT = (0.75, 0.15, 0.62)


def _draw_iso_block():
    """2:1 dimetric stone house block with a flat roof, 96x96."""
    f = _Fig(96, 96)
    top, wl, wh = 12, 40, 40   # top-diamond apex y, half width, wall height
    cx = 48
    L, F, R, B = (cx - wl, top + wl / 2), (cx, top + wl), (cx + wl, top + wl / 2), (cx, top)
    lu, ru = (wl, wl / 2), (wl, -wl / 2)   # left-face and right-face width vectors
    f.part()
    f.poly([B, R, F, L], "roof", shade="flat", normal=_N_TOP)
    f.poly([L, F, (F[0], F[1] + wh), (L[0], L[1] + wh)], "stone", shade="flat", normal=_N_LEFT)
    f.poly([F, R, (R[0], R[1] + wh), (F[0], F[1] + wh)], "stone", shade="flat", normal=_N_RIGHT)
    # recessed roof: floor one step down, inner parapet walls on the far side in shadow
    ins = 6
    fb, fr, ff, fl = (B[0], B[1] + ins / 2), (R[0] - ins, R[1]), (F[0], F[1] - ins / 2), (L[0] + ins, L[1])
    f.poly([fb, fr, ff, fl], "roof", shade="flat", normal=_N_TOP, bias=-2)
    f.poly([(fb[0], fb[1] + 3), (fr[0], fr[1] + 3), ff, fl], "roof", shade="flat", normal=_N_TOP, bias=-1)
    # base course and a lit front corner
    f.poly(_iso_face(L, lu, (0, 1), 0, 1, wh - 6, wh), "stone", shade="flat", normal=_N_LEFT, bias=-1)
    f.poly(_iso_face(F, ru, (0, 1), 0, 1, wh - 6, wh), "stone", shade="flat", normal=_N_RIGHT, bias=-1)
    f.poly(_iso_face(L, lu, (0, 1), 0.95, 1.0, 0, wh - 6), "stone", shade="flat", normal=_N_LEFT, bias=1)
    f.part()
    f.poly(_iso_face(L, lu, (0, 1), 0.50, 0.78, 14, wh - 0.5), "wood", shade="flat", normal=_N_LEFT, bias=-1)
    f.poly(_iso_face(L, lu, (0, 1), 0.54, 0.74, 17, wh - 0.5), "wood", shade="flat", normal=_N_LEFT)
    f.poly(_iso_face(L, lu, (0, 1), 0.54, 0.74, 17, 19), "wood", shade="flat", normal=_N_LEFT, bias=-1)
    f.poly(_iso_face(L, lu, (0, 1), 0.69, 0.72, 27, 30), "brass", shade="flat", normal=_N_LEFT, bias=1)
    for face, u, n, spans in ((L, lu, _N_LEFT, ((0.12, 0.36),)), (F, ru, _N_RIGHT, ((0.18, 0.42), (0.58, 0.82)))):
        for u0, u1 in spans:
            f.poly(_iso_face(face, u, (0, 1), u0, u1, 8, 24), "wood", shade="flat", normal=n, bias=-1)
            f.poly(_iso_face(face, u, (0, 1), u0 + 0.04, u1 - 0.04, 10, 22), "gem", shade="flat", normal=n, bias=-1)
            f.poly(_iso_face(face, u, (0, 1), u0 + 0.04, u1 - 0.04, 10, 13), "gem", shade="flat", normal=n, bias=1)
    return f


def _draw_iso_tower():
    """2:1 dimetric stone tower with a pyramid roof, 96x120."""
    f = _Fig(96, 120)
    cx, wl, wtop, wh = 48, 24, 52, 52
    L, F, R = (cx - wl, wtop), (cx, wtop + wl / 2), (cx + wl, wtop)
    f.part()
    f.poly([L, F, (F[0], F[1] + wh), (L[0], L[1] + wh)], "stone", shade="flat", normal=_N_LEFT, bias=1)
    f.poly([F, R, (R[0], R[1] + wh), (F[0], F[1] + wh)], "stone", shade="flat", normal=_N_RIGHT, bias=1)
    f.poly(_iso_face(L, (wl, wl / 2), (0, 1), 0, 1, 26, 29), "stone", shade="flat", normal=_N_LEFT)
    f.poly(_iso_face(F, (wl, -wl / 2), (0, 1), 0, 1, 26, 29), "stone", shade="flat", normal=_N_RIGHT)
    f.part()
    f.poly(_iso_face(L, (wl, wl / 2), (0, 1), 0.38, 0.72, 36, wh - 0.5), "wood", shade="flat", normal=_N_LEFT)
    f.poly(_iso_face(L, (wl, wl / 2), (0, 1), 0.45, 0.6, 12, 21), "ink", shade="flat", normal=_N_LEFT, tone=1, keep=True)
    f.poly(_iso_face(F, (wl, -wl / 2), (0, 1), 0.42, 0.58, 12, 21), "ink", shade="flat", normal=_N_RIGHT, tone=1, keep=True)
    f.part()
    rl = 31
    EL, EF, ER = (cx - rl, wtop + 1), (cx, wtop + 1 + rl / 2), (cx + rl, wtop + 1)
    apex = (cx, 5)
    f.poly([EL, EF, (EF[0], EF[1] + 3), (EL[0], EL[1] + 3)], "wood", shade="flat", normal=_N_LEFT)
    f.poly([EF, ER, (ER[0], ER[1] + 3), (EF[0], EF[1] + 3)], "wood", shade="flat", normal=_N_RIGHT)
    f.poly([apex, EL, EF], "roof", shade="flat", normal=(-0.6, -0.45, 0.65))
    f.poly([apex, EF, ER], "roof", shade="flat", normal=(0.6, -0.45, 0.65))
    f.cap(apex[0], apex[1] + 2, EF[0], EF[1] - 1, 0.7, role="roof", shade="flat", tone=4, keep=True)
    f.cap(EF[0] + 1, EF[1] - 1, ER[0] - 2, ER[1] + 0.5, 0.7, role="roof", shade="flat", tone=0, keep=True)
    f.part()
    f.cap(cx, 1.5, cx, 7, 1.2, role="brass")
    return f


def _draw_mech():
    """Bipedal mech with an arm cannon, 96x96, facing right (six heads tall)."""
    f = _Fig(96, 96)
    _humanoid_joints(f, hip=(48, 55), neck=(48, 20),
                     legs=(((43, 55), (37, 69), (37, 86)), ((52, 55), (58, 69), (57.5, 86))),
                     arm_w=((58, 30), (81, 42.5)), weapon=(92, 42.5), arm_o=((36, 27), (36, 57)))
    # far arm + pauldron
    f.bone("arm_o").part()
    f.cap(36, 30, 31, 44, 4.6, 4.2, role="armor", bias=-1)
    f.cap(31, 44, 35, 55, 4.2, 3.8, role="armor", bias=-1)
    f.ell(36, 57, 4.4, 4.0, "metal", bias=-1)
    f.ell(36, 25, 9, 7, "metal", bias=-1)
    # far leg
    f.part()
    f.bone("thigh_f").cap(43, 55, 37, 69, 6.0, 5.4, role="armor", bias=-1)
    f.bone("shin_f").ell(37, 69, 4.4, 4.4, "metal", bias=-1)
    f.poly([(31, 70), (43, 70), (41, 86), (33, 86)], "armor", bevel=3, bias=-1)
    f.bone("foot_f").poly([(22, 85), (42, 85), (45, 94.5), (20, 94.5)], "armor", bevel=2.5, bias=-1)
    # hull
    f.bone("torso").part()
    f.poly([(30, 20), (60, 20), (65, 30), (62, 48), (34, 50), (28, 36)], "armor", bevel=4.5)
    f.rect(36, 48, 58, 56, "metal", bevel=2)
    f.rect(40, 34, 56, 37.5, "armor", bevel=1, bias=-1)
    f.rect(40, 40, 56, 43.5, "armor", bevel=1, bias=-1)
    # cockpit head
    f.bone("head").part()
    f.cap(43, 8.5, 41.5, 2, 0.8, role="metal")
    f.poly([(40, 8), (54, 8), (58.5, 12), (58.5, 20.5), (40, 20.5), (38, 14)], "armor", bevel=2.5)
    f.rect(49, 12, 58, 15.5, "gem", bevel=1)
    # near leg
    f.part()
    f.bone("thigh_n").cap(52, 55, 58, 69, 6.6, 5.8, role="armor")
    f.bone("shin_n").ell(58, 69, 4.8, 4.8, "metal")
    f.poly([(51, 70), (64, 70), (62, 86), (53, 86)], "armor", bevel=3)
    f.bone("foot_n").poly([(45, 85), (68, 85), (73, 94.5), (43, 94.5)], "armor", bevel=2.5)
    # near pauldron + cannon arm
    f.bone("arm_w").part()
    f.cap(58, 30, 62, 39, 4.6, 4.2, role="metal")
    f.poly([(56, 37), (80, 37), (82, 47), (57, 48)], "armor", bevel=2.5)
    f.bone("weapon").cap(80, 42.5, 91.5, 42.5, 2.8, role="metal")
    f.rect(89, 39, 92.5, 46, "metal", bevel=1)
    f.bone("arm_w").ell(58, 24.5, 10, 8, "metal")
    return f


def _draw_starfighter():
    """Top-down starfighter facing up, 64x64."""
    f = _Fig(64, 64, ground=False)
    f.part()
    f.cap(24, 40, 24, 53, 3.6, role="metal")
    f.cap(40, 40, 40, 53, 3.6, role="metal")
    f.ell(24, 57, 2.4, 3.4, "flame")
    f.ell(40, 57, 2.4, 3.4, "flame")
    f.part()
    f.poly([(28, 25), (6, 43), (5.5, 50), (28, 46)], "plating", bevel=2.5)
    f.poly([(36, 25), (58, 43), (58.5, 50), (36, 46)], "plating", bevel=2.5)
    f.cap(6, 35, 6, 50, 1.5, role="metal")
    f.cap(58, 35, 58, 50, 1.5, role="metal")
    f.part()
    f.poly([(32, 2), (36, 14), (37, 46), (34.5, 53), (29.5, 53), (27, 46), (28, 14)], "metal", bevel=3.5)
    f.ell(32, 21, 3.2, 6.2, "gem")
    return f


# --------------------------------------------------------------------------------------------
# Archetype registry
# --------------------------------------------------------------------------------------------

_HERO = "about 4 heads tall (head = 1/4 of the figure height)"
# archetype -> drawing, mirror, default size, Mode 8 1.0 size, view, facing, rig, proportions, subject
_TABLE = {
    "humanoid_right": ("humanoid", False, (64, 72), (32, 36), "side", "right", "humanoid", _HERO,
                       "hooded wanderer with a cloak and a staff"),
    "humanoid_left": ("humanoid", True, (64, 72), (32, 36), "side", "left", "humanoid", _HERO,
                      "hooded wanderer with a cloak and a staff"),
    "quadruped_left": ("quadruped", False, (80, 56), (40, 28), "side", "left", "quadruped",
                       "wolf: body 1.6x the shoulder height, head 1/4 of the body length", "wolf"),
    "quadruped_right": ("quadruped", True, (80, 56), (40, 28), "side", "right", "quadruped",
                        "wolf: body 1.6x the shoulder height, head 1/4 of the body length", "wolf"),
    "boss_quadruped_left": ("boss", False, (144, 144), (72, 72), "side", "left", "boss_quadruped",
                            "heavy beast, twice the hero's height with antlers", "armored antlered beast"),
    "boss_quadruped_right": ("boss", True, (144, 144), (72, 72), "side", "right", "boss_quadruped",
                             "heavy beast, twice the hero's height with antlers", "armored antlered beast"),
    "flyer": ("flyer", False, (48, 48), (24, 24), "front", None, "flyer",
              "round body, wingspan 2x the body width", "bat-winged flyer, hovering"),
    "shrine": ("shrine", False, (48, 80), (24, 40), "front", None, None,
               "pillar 3 roof-widths tall", "stone shrine with a glowing gem"),
    "slime": ("slime", False, (48, 40), (24, 20), "side", None, "blob", "squat dome, 2:1 wide", "slime"),
    "knight_right": ("knight", False, (64, 72), (32, 36), "side", "right", "humanoid", _HERO,
                     "armored knight with plumed helm, flowing cloak, kite shield and sword"),
    "knight_left": ("knight", True, (64, 72), (32, 36), "side", "left", "humanoid", _HERO,
                    "armored knight with plumed helm, flowing cloak, kite shield and sword"),
    "adventurer_right": ("adventurer", False, (64, 72), (32, 36), "side", "right", "humanoid", _HERO,
                         "uncloaked adventurer, sword held low"),
    "adventurer_left": ("adventurer", True, (64, 72), (32, 36), "side", "left", "humanoid", _HERO,
                        "uncloaked adventurer, sword held low"),
    "topdown_hero": ("topdown", False, (48, 48), (32, 32), "3/4 top-down", "down", "topdown",
                     "about 3 heads tall (head = 1/3 of the figure height)", "top-down hero with a sword"),
    "portrait_bust": ("portrait", False, (96, 96), (64, 64), "3/4 bust", "right", None,
                      "head about 1/2 of the frame height", "head-and-shoulders dialogue portrait"),
    "isometric_block": ("iso_block", False, (96, 96), (64, 64), "2:1 dimetric", None, None,
                        "cube, wall height = half the footprint width", "stone house block with a flat roof"),
    "isometric_tower": ("iso_tower", False, (96, 120), (64, 80), "2:1 dimetric", None, None,
                        "walls 2x the footprint width, pyramid roof", "stone tower with a pyramid roof"),
    "mech_right": ("mech", False, (96, 96), (48, 48), "side", "right", "mech",
                   "about 6 heads tall (cockpit = 1/6 of the height)", "bipedal mech with an arm cannon"),
    "mech_left": ("mech", True, (96, 96), (48, 48), "side", "left", "mech",
                  "about 6 heads tall (cockpit = 1/6 of the height)", "bipedal mech with an arm cannon"),
    "starfighter": ("starfighter", False, (64, 64), (32, 32), "top-down", "up", "vehicle",
                    "fuselage 3/4 of the canvas, wingspan the full width", "starfighter"),
}

DRAFT_SIZES: dict[str, tuple[int, int]] = {k: v[2] for k, v in _TABLE.items()}
LEGACY_SIZES: dict[str, tuple[int, int]] = {k: v[3] for k, v in _TABLE.items()}
ARCHETYPE_INFO: dict[str, dict] = {
    k: {"size": list(v[2]), "legacy_size": list(v[3]), "view": v[4], "facing": v[5], "rig": v[6],
        "proportions": v[7], "subject": v[8], "mirror_of": None}
    for k, v in _TABLE.items()
}
for _k, _v in _TABLE.items():
    if _v[1]:
        ARCHETYPE_INFO[_k]["mirror_of"] = next(a for a, w in _TABLE.items() if w[0] == _v[0] and not w[1])


def _poses_info() -> None:
    from .keyframes import _poses_of

    for k, v in _TABLE.items():
        ARCHETYPE_INFO[k]["poses"] = list(_poses_of(v[0]))

_DRAWINGS = {
    "humanoid": _draw_humanoid, "quadruped": _draw_quadruped, "boss": _draw_boss, "flyer": _draw_flyer,
    "shrine": _draw_shrine, "slime": _draw_slime, "knight": _draw_knight, "adventurer": _draw_adventurer,
    "topdown": _draw_topdown, "portrait": _draw_portrait, "iso_block": _draw_iso_block,
    "iso_tower": _draw_iso_tower, "mech": _draw_mech, "starfighter": _draw_starfighter,
}


@functools.lru_cache(maxsize=256)
def _render_cached(drawing: str, w: int, h: int):
    role_idx, tone, names = _rasterize(_DRAWINGS[drawing](), w, h)
    role_idx.setflags(write=False)
    tone.setflags(write=False)
    return role_idx, tone, tuple(names)


def make_draft_image(
    archetype: str,
    palette_path: str | None = None,
    size: tuple[int, int] | None = None,
    pose: str | None = None,
) -> Image.Image:
    """Return a shaded pose blockout (RGBA, binary alpha) colored from `palette_path`'s material ramps.

    `size` defaults to :data:`DRAFT_SIZES`; any other size (for example :data:`LEGACY_SIZES`) is drawn
    natively at that size, not rescaled. `pose` (``ARCHETYPE_INFO[archetype]["poses"]``, default
    ``idle`` = the rest drawing) poses the blockout's skeleton first (:mod:`mode8.keyframes`): walk and
    run keys, ``windup`` / ``attack`` / ``recover``, ``jump``, ``hurt`` ...; the posed figure is lit
    again from the top-left and keeps its feet on the ground line.
    """
    if archetype not in ARCHETYPES:
        raise InputError(f"unknown archetype '{archetype}'; choose from {', '.join(ARCHETYPES)}", param="archetype")
    size = check_size(size)
    drawing, mirror = _TABLE[archetype][0], _TABLE[archetype][1]
    w, h = size if size is not None else _TABLE[archetype][2]
    if pose is None or pose == "idle":
        role_idx, tone, names = _render_cached(drawing, int(w), int(h))
    else:
        from .keyframes import _render_posed_cached, pose_names

        if not isinstance(pose, str) or pose not in pose_names(archetype):
            raise InputError(f"unknown pose {pose!r} for {archetype}; choose from {', '.join(pose_names(archetype))}",
                             param="pose")
        role_idx, tone, names = _render_posed_cached(drawing, pose, int(w), int(h))
    ramps = _region_ramps(role_idx, names, palette_path)
    budget = 32 if archetype == "portrait_bust" else 16
    tone = _color_budget(role_idx, tone, names, ramps, budget)
    im = _break_checkers(_merge_rare_colors(_colorize(role_idx, tone, names, ramps)))
    return im.transpose(Image.FLIP_LEFT_RIGHT) if mirror else im.copy()   # a writable image


MAJOR_REGION = 0.12   # share of the figure that makes a material a major region (P5: three values)


def _region_ramps(role_idx, names, palette) -> dict[str, list[tuple[int, int, int]]]:
    """The ramps a draft is colored with: the palette's own material ramps, except that a material covering
    a major region of this figure (:data:`MAJOR_REGION`) uses its completed ramp (:func:`_complete_ramp`), so
    a big area never shades in fewer than three values while small accents keep the palette's ramp."""
    raw = _ramps_for(palette, complete=False)
    if palette is None:
        return raw
    full = _ramps_for(palette, complete=True)
    area = max(1, int((role_idx >= 0).sum()))
    out = dict(raw)
    for r, name in enumerate(names):
        if (role_idx == r).sum() >= MAJOR_REGION * area:
            out[name] = full[name]
    return out


def _merge_rare_colors(im: Image.Image, min_px: int = 4) -> Image.Image:
    """Recolor any color covering fewer than `min_px` pixels (an eye, a glint) with the nearest color
    (OKLab) the image uses more, so every color covers at least 4 px (P7)."""
    from .ramps import oklab

    a = np.array(im)
    m = a[..., 3] == 255
    cols, inv, cnt = np.unique(a[m][:, :3], axis=0, return_inverse=True, return_counts=True)
    rare = cnt < min_px
    if not rare.any() or rare.all():
        return im
    lab = oklab(cols.astype(float))
    common = np.nonzero(~rare)[0]
    remap = np.arange(len(cols))
    for i in np.nonzero(rare)[0]:
        remap[i] = common[np.argmin(((lab[common] - lab[i]) ** 2).sum(-1))]
    rgb = a[..., :3].copy()
    rgb[m] = cols[remap[inv.ravel()]]
    a[..., :3] = rgb
    return Image.fromarray(a, "RGBA")


def _color_budget(role_idx, tone, names, ramps, budget: int):
    """Merge the least-used tones into a neighbouring tone of the same material until the draft uses at
    most `budget` colors (P7: 16 per sprite, 32 per portrait). Materials keep three values while any
    material still has four or more."""
    tone = np.array(tone)
    for _ in range(64):
        counts: dict[tuple[int, int], int] = {}
        for r in range(len(names)):
            m = role_idx == r
            if m.any():
                for t, c in zip(*np.unique(tone[m], return_counts=True)):
                    counts[(r, int(t))] = int(c)
        by_color: dict[tuple, int] = {}
        for (r, t), c in counts.items():
            col = tuple(ramps[names[r]][t])
            by_color[col] = by_color.get(col, 0) + c
        if len(by_color) <= budget:
            break
        tones_of = {r: sorted(t for (rr, t) in counts if rr == r) for r in {k[0] for k in counts}}

        area = {r: sum(c for (rr, _t), c in counts.items() if rr == r) for r in tones_of}

        def cost(k):   # a tone that is a small share of its material goes first (accents keep their shading)
            return by_color[tuple(ramps[names[k[0]]][k[1]])] / area[k[0]]

        total = max(1, sum(area.values()))
        major = {r for r, a in area.items() if a >= 0.12 * total}
        # first thin out materials with 4+ tones, then minor materials, and only then take a major
        # material below three values (P5 asks 3 values of each major material)
        cands = ([k for k in counts if len(tones_of[k[0]]) >= 4]
                 or [k for k in counts if len(tones_of[k[0]]) >= 2 and k[0] not in major]
                 or [k for k in counts if len(tones_of[k[0]]) >= 2])
        if not cands:
            break
        r, t = min(cands, key=lambda k: (cost(k), k))
        others = [q for q in tones_of[r] if q != t]
        target = min(others, key=lambda q: (abs(q - t), abs(q - 2)))
        tone[(role_idx == r) & (tone == t)] = target
    return tone


def make_draft(
    archetype: str,
    out_path: str,
    palette_path: str | None = None,
    size: tuple[int, int] | None = None,
    pose: str | None = None,
) -> dict:
    """Create a shaded pose blockout colored from `palette_path` and save it to `out_path`.

    The report is ``{out, archetype, size}``, plus ``pose`` when one was asked for."""
    im = make_draft_image(archetype, palette_path, size, pose=pose)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    im.save(out_path)
    rep = {"out": out_path, "archetype": archetype, "size": [im.width, im.height]}
    if pose is not None:
        rep["pose"] = pose
    return rep


# --------------------------------------------------------------------------------------------
# Drafts from a concept image (two-stage path, stage 1)
# --------------------------------------------------------------------------------------------

_BG_TOL = 0.085        # largest OKLab distance from the measured background that counts as background
_SHADOW_AB_TOL = 0.035  # chroma tolerance for "background color, only darker" (baked ground shadow)


def _components(mask: np.ndarray) -> tuple[np.ndarray, int]:
    """4-connected component labels (1..n) of a boolean mask; 0 = background."""
    H, W = mask.shape
    lab = np.zeros((H, W), np.int32)
    n = 0
    for y, x in zip(*np.nonzero(mask)):
        if lab[y, x]:
            continue
        n += 1
        stack = [(y, x)]
        lab[y, x] = n
        while stack:
            cy, cx = stack.pop()
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < H and 0 <= nx < W and mask[ny, nx] and not lab[ny, nx]:
                    lab[ny, nx] = n
                    stack.append((ny, nx))
    return lab, n


def _flood(seed: np.ndarray, allowed: np.ndarray) -> np.ndarray:
    """Pixels of `allowed` 4-connected to `seed` (iterative vectorized dilation)."""
    cur = seed & allowed
    while True:
        nxt = cur.copy()
        nxt[1:] |= cur[:-1]
        nxt[:-1] |= cur[1:]
        nxt[:, 1:] |= cur[:, :-1]
        nxt[:, :-1] |= cur[:, 1:]
        nxt &= allowed
        if (nxt == cur).all():
            return cur
        cur = nxt


def _subject_mask(rgba: np.ndarray, key=None) -> tuple[np.ndarray, dict]:
    """Opaque-subject mask of a concept render: alpha when the image has a real transparent background,
    else the background measured on the border ring (or `key`) flood-filled from the border, plus
    enclosed pockets of the same color (the gap between the legs), minus a baked ground shadow."""
    from .ramps import oklab

    H, W = rgba.shape[:2]
    alpha = rgba[..., 3]
    info = {"background": None, "background_tol": None, "background_px": 0, "shadow_px": 0}
    ring = np.zeros((H, W), bool)
    bw = max(1, min(H, W) // 64)
    ring[:bw], ring[-bw:], ring[:, :bw], ring[:, -bw:] = True, True, True, True
    if (alpha[ring] < 128).mean() > 0.5:
        return alpha >= 128, info
    lab = oklab(rgba[..., :3].astype(float))
    bg = np.median(rgba[..., :3][ring].astype(float), axis=0) if key is None else np.asarray(key, float)
    info["background"] = "#%02x%02x%02x" % tuple(int(round(v)) for v in bg)
    bgl = oklab(bg)
    dist = np.linalg.norm(lab - bgl, axis=-1)
    # tolerance from the background's own noise: renders have near-flat backgrounds, and armor or fur
    # can sit within 0.05 of them
    tol = float(np.clip(3.0 * np.percentile(dist[ring], 99) + 0.015, 0.025, _BG_TOL))
    info["background_tol"] = round(tol, 4)
    background = _flood(ring, dist <= tol)
    # enclosed pockets: strictly background-colored regions the flood could not reach
    pockets, pn = _components((dist <= tol * 0.5) & ~background)
    if pn:
        sizes = np.bincount(pockets.ravel())
        big = np.nonzero(sizes[1:] >= max(16, 0.0015 * H * W))[0] + 1
        background |= _flood(np.isin(pockets, big), dist <= tol)
    subject = ~background
    # baked ground shadow: background hue, only darker, a wide band at the subject's feet
    rows = np.nonzero(subject.any(axis=1))[0]
    if len(rows):
        top, bottom = rows[0], rows[-1]
        band = np.zeros((H, W), bool)
        band[top + int(0.75 * (bottom - top)):] = True
        scale = np.clip(lab[..., 0] / max(bgl[0], 1e-3), 0, 1)[..., None]
        ab_off = np.linalg.norm(lab[..., 1:] - bgl[1:] * scale, axis=-1)
        chroma = np.hypot(lab[..., 1], lab[..., 2])
        bg_c = float(np.hypot(bgl[1], bgl[2]))
        hue = np.degrees(np.arctan2(lab[..., 2], lab[..., 1]))
        dh = np.abs((hue - math.degrees(math.atan2(bgl[2], bgl[1])) + 180.0) % 360.0 - 180.0)
        same_hue = (ab_off < _SHADOW_AB_TOL) | ((bg_c > 0.06) & (dh < 25.0) & (chroma <= bg_c + 0.02))
        shadowish = subject & band & (lab[..., 0] < bgl[0] - 0.01) & same_hue
        # shadow rows: from the first band row whose shadow-colored run reaches well past the figure
        # just above it (the feet), down to the bottom; a dark boot within the feet's width never starts it
        band_top = top + int(0.75 * (bottom - top))
        body = subject & ~shadowish
        reach = max(2, int(0.06 * (bottom - top + 1)))
        margin = reach
        rows_ok = np.zeros(H, bool)
        for y in range(band_top, bottom + 1):
            xs = np.nonzero(shadowish[y])[0]
            if not len(xs):
                continue
            cols = np.nonzero(body[max(0, y - reach):y].any(axis=0))[0]
            if not len(cols) or xs[0] < cols[0] - margin or xs[-1] > cols[-1] + margin:
                rows_ok[y:] = True
                break
        shadowish &= rows_ok[:, None]
        # a shadow pixel lies under open background (legs and boots have the figure above them):
        # peel the band from the top, one row per pass
        k = max(2, int(round(0.035 * (bottom - top + 1))))
        for _ in range(k + 1):
            above = np.zeros((H, W), bool)
            for dy in range(1, k + 1):
                above[dy:] |= ~subject[:-dy]
            peel = shadowish & subject & above
            if not peel.any():
                break
            subject &= ~peel
            info["shadow_px"] += int(peel.sum())
    # drop specks: keep components holding at least 2% of the largest one
    lab_c, n = _components(subject)
    if n > 1:
        sizes = np.bincount(lab_c.ravel())[1:]
        subject = np.isin(lab_c, np.nonzero(sizes >= max(4, 0.02 * sizes.max()))[0] + 1)
    info["background_px"] = int((~subject).sum())
    return subject, info


def _despill(rgba: np.ndarray, mask: np.ndarray, bg_hex: str) -> np.ndarray:
    """Neutralize background-hued fringe on the subject's rim (2px): keep lightness, drop the chroma that
    points toward the background color."""
    from .ramps import oklab

    bg = oklab(np.array([int(bg_hex[i:i + 2], 16) for i in (1, 3, 5)], float))
    bab = bg[1:]
    bc = float(np.hypot(*bab))
    if bc < 0.04:
        return rgba
    near = np.zeros_like(mask)
    for dy in (-2, -1, 0, 1, 2):
        for dx in (-2, -1, 0, 1, 2):
            near |= _shift(~mask, dx, dy, False)
    rim = mask & near
    if not rim.any():
        return rgba
    lab = oklab(rgba[..., :3][rim].astype(float))
    along = (lab[:, 1:] @ bab) / bc   # chroma component toward the background hue
    spill = np.clip(along, 0, None)[:, None] * (bab / bc)[None]
    lab[:, 1:] -= spill
    out = rgba.copy()
    out[..., :3][rim] = np.clip(np.round(_oklab_to_srgb(lab)), 0, 255).astype(np.uint8)
    return out


def _kmeans_oklab(lab: np.ndarray, k: int, iters: int = 16) -> np.ndarray:
    """Deterministic k-means in OKLab (init: lightness quantiles), returns (k, 3) centers."""
    uniq = np.unique(np.round(lab, 4), axis=0)
    if len(uniq) <= k:
        return uniq
    order = np.argsort(lab[:, 0])
    cent = lab[order[np.linspace(0, len(order) - 1, k).astype(int)]].copy()
    for _ in range(iters):
        a = ((lab[:, None] - cent[None]) ** 2).sum(-1).argmin(1)
        for i in range(k):
            sel = lab[a == i]
            if len(sel):
                cent[i] = sel.mean(0)
    return cent


def make_draft_from_image(
    image,
    size: tuple[int, int],
    palette=None,
    colors: int | None = None,
    key_color=None,
) -> tuple[Image.Image, dict]:
    """Turn a concept render into a draft of `size`: key the background, crop to the subject, area-reduce
    into the canvas (aspect kept, 1px transparent border, subject standing on the last row inside it) and
    quantize to `colors` OKLab clusters (default 16) or to `palette`.

    `image` is a PIL image or a path. The background is the image's transparency when it has one, else the
    median color of its border ring (or `key_color`); background pockets enclosed by the subject (between
    the legs) are removed too, and a wide, dark, background-hued band at the subject's feet (a baked
    ground shadow) is dropped. Returns ``(draft, info)``.
    """
    from .ramps import oklab

    size = check_size(size)
    if size is None:
        raise InputError("size is required (the draft canvas, e.g. 48x54)", param="size")
    if isinstance(image, (str, os.PathLike)):
        if not os.path.isfile(image):
            raise InputError(f"image not found: {image}", param="image")
        with Image.open(image) as src:
            im = src.convert("RGBA")
    else:
        im = image.convert("RGBA")
    if colors is not None and (isinstance(colors, bool) or int(colors) < 2):
        raise InputError(f"colors must be >= 2, got {colors!r}", param="colors")
    W, H = size
    long_side = max(im.size)
    work = max(256, 6 * max(W, H))
    if long_side > work:   # key at a working resolution well above the target, not at full size
        f = work / long_side
        im = im.resize((max(1, round(im.width * f)), max(1, round(im.height * f))), Image.BOX)
    rgba = np.asarray(im)
    mask, info = _subject_mask(rgba, key_color)
    if not mask.any():
        raise InputError("no subject found: the image is all background", param="image")
    if info["background"] is not None:
        rgba = _despill(rgba, mask, info["background"])
    ys, xs = np.nonzero(mask)
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    inner_w, inner_h = max(1, W - 2), max(1, H - 2)
    scale = min(inner_w / (x1 - x0), inner_h / (y1 - y0))
    tw, th = max(1, int(round((x1 - x0) * scale))), max(1, int(round((y1 - y0) * scale)))
    # area-reduce premultiplied linear color + coverage
    crop = rgba[y0:y1, x0:x1, :3].astype(float) / 255.0
    lin = np.where(crop <= 0.04045, crop / 12.92, ((crop + 0.055) / 1.055) ** 2.4)
    cov = mask[y0:y1, x0:x1].astype(float)
    chans = []
    for c in range(3):
        chans.append(np.asarray(Image.fromarray((lin[..., c] * cov).astype(np.float32), "F").resize((tw, th), Image.BOX)))
    a = np.asarray(Image.fromarray(cov.astype(np.float32), "F").resize((tw, th), Image.BOX))
    solid = a >= 0.5
    col = np.stack(chans, -1) / np.maximum(a, 1e-6)[..., None]
    col = np.clip(col, 0, 1)
    srgb = np.where(col <= 0.0031308, col * 12.92, 1.055 * col ** (1 / 2.4) - 0.055) * 255.0
    px = srgb[solid]
    if len(px) == 0:
        raise InputError(f"the subject vanishes at {W}x{H}; use a larger size", param="size")
    plab = oklab(px)
    pal_rgb = None
    if palette is not None:
        from .pixelize import palette_colors

        pal_rgb = np.array([c for c in palette_colors(palette).tolist() if tuple(c) != (0, 0, 0)], float)
        if len(pal_rgb) == 0:
            raise InputError("palette has no colors other than #000000", param="palette")
    k = int(colors) if colors is not None else (min(16, len(pal_rgb)) if pal_rgb is not None else 16)
    cent = _kmeans_oklab(plab, k)
    assign = ((plab[:, None] - cent[None]) ** 2).sum(-1).argmin(1)
    if pal_rgb is not None:
        pal_lab = oklab(pal_rgb)
        cmap = ((cent[:, None] - pal_lab[None]) ** 2).sum(-1).argmin(1)
        out_cols = pal_rgb[cmap[assign]]
    else:
        out_cols = _oklab_to_srgb(cent)[assign]
    out = np.zeros((th, tw, 4), np.uint8)
    out[solid, :3] = np.clip(np.round(out_cols), 0, 255).astype(np.uint8)
    out[solid, 3] = 255
    # no #000000 inside drafts (Mode 8 reserves it for the outer outline)
    blk = solid & (out[..., :3] == 0).all(-1)
    out[blk, :3] = (12, 12, 20) if pal_rgb is None else pal_rgb[oklab(pal_rgb)[:, 0].argmin()].astype(np.uint8)
    out = _despeckle(out)
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    canvas.paste(Image.fromarray(out, "RGBA"), (1 + (inner_w - tw) // 2, 1 + inner_h - th))
    info.update({"size": [W, H], "subject_box": [int(x0), int(y0), int(x1), int(y1)],
                 "scale": round(float(scale), 5), "colors_used": int(len(np.unique(out[solid][:, :3], axis=0)))})
    return canvas, info


def _oklab_to_srgb(lab: np.ndarray) -> np.ndarray:
    lab = np.asarray(lab, float)
    lms = (lab @ np.array([[1.0, 0.3963377774, 0.2158037573],
                           [1.0, -0.1055613458, -0.0638541728],
                           [1.0, -0.0894841775, -1.2914855480]]).T) ** 3
    lin = np.clip(lms @ np.array([[4.0767416621, -3.3077115913, 0.2309699292],
                                  [-1.2684380046, 2.6097574011, -0.3413193965],
                                  [-0.0041960863, -0.7034186147, 1.7076147010]]).T, 0, 1)
    return np.where(lin <= 0.0031308, lin * 12.92, 1.055 * lin ** (1 / 2.4) - 0.055) * 255.0


def _despeckle(rgba: np.ndarray) -> np.ndarray:
    """Recolor opaque pixels that match none of their 8 neighbours with the most common neighbour color."""
    out = rgba.copy()
    H, W = rgba.shape[:2]
    op = rgba[..., 3] == 255
    key = (rgba[..., 0].astype(np.int64) << 16) | (rgba[..., 1].astype(np.int64) << 8) | rgba[..., 2]
    key = np.where(op, key, -1)
    pad = np.pad(key, 1, constant_values=-1)
    same = np.zeros((H, W), int)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx or dy:
                same += pad[1 + dy:1 + dy + H, 1 + dx:1 + dx + W] == key
    for y, x in zip(*np.nonzero(op & (same == 0))):
        nb = [pad[1 + y + dy, 1 + x + dx] for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dx or dy)]
        nb = [v for v in nb if v >= 0]
        if len(nb) >= 5:
            v = max(set(nb), key=nb.count)
            out[y, x, :3] = ((v >> 16) & 255, (v >> 8) & 255, v & 255)
    return out


def draft_from_image(
    image_path: str,
    out_path: str,
    size: tuple[int, int],
    palette_path: str | None = None,
    colors: int | None = None,
    key_color=None,
) -> dict:
    """File wrapper of :func:`make_draft_from_image`: write the draft PNG and return the report
    ``{out, source, size, colors_used, background, background_px, shadow_px, subject_box, scale}``."""
    im, info = make_draft_from_image(image_path, size, palette=palette_path, colors=colors, key_color=key_color)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    im.save(out_path)
    return {"out": out_path, "source": image_path, **info}


_poses_info()
