"""mode8.recolor: Deterministic palette-swap variants + a Godot 4 palette-swap shader.

  * :func:`ramp_groups` splits a palette into coherent hue / neutral ramps (dark -> light, OKLab L).
  * :func:`color_families` groups a sprite's colors into materials (tinted greys apart from saturated
    hues); :func:`destination_ramps` lists a palette's ramps (its ``#ramp`` declarations first).
  * :func:`auto_color_map` / :func:`recolor_plan` map every source color onto a destination palette:
    each material is paired with a ramp by neutrality and hue (steel stays the palette's metal), then
    mapped by value, strictly ordered within a material and with bounded inversions across them.
  * :func:`apply_color_map` is an exact per-pixel remap: no dithering, no new colors, alpha and the
    `#000000` outline untouched.
  * :func:`recolor_sprites` batch-recolors PNG files; :func:`export_palette_shader` writes a lookup
    texture + `.gdshader` + `ShaderMaterial` `.tres` so a single sprite sheet can swap palettes at runtime.
"""
from __future__ import annotations

import glob
import json
import math
import numbers
import os
import re

import numpy as np
from PIL import Image

from .errors import InputError, NotFoundError, validate_output_name
from . import _fsio
from .godot_paths import check_ref, godot_ref, normalize_prefix
from .pixelize import load_palette, palette_colors, resolve_palette, srgb_to_oklab

RGB = tuple[int, int, int]
BLACK: RGB = (0, 0, 0)

NEUTRAL_CHROMA = 0.035  # OKLab chroma below which a color belongs to the neutral (grey) ramp
HUE_GAP = 28.0  # degrees: a larger hue jump between neighbours starts a new ramp
MAX_RAMP_SPAN = 70.0  # degrees: a single ramp never spans a wider hue arc

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")


def _hex(c) -> str:
    return "#%02x%02x%02x" % tuple(int(v) for v in c[:3])


def _parse_hex(s: str) -> RGB:
    m = _HEX_RE.match(str(s).strip())
    if not m:
        raise InputError(f"expected a #rrggbb color, got {s!r}")
    h = m.group(1)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _parse_rgb(val) -> RGB:
    """Strictly parse a `#rrggbb` string or a 3-element integer sequence with channels in 0..255."""
    if isinstance(val, str):
        return _parse_hex(val)
    if isinstance(val, (bytes, bytearray)) or not hasattr(val, "__len__") or not hasattr(val, "__iter__"):
        raise InputError(f"expected a #rrggbb color or an [r, g, b] list, got {val!r}")
    items = list(val)
    if len(items) != 3:
        raise InputError(f"expected exactly 3 color channels, got {len(items)}: {val!r}")
    out = []
    for ch in items:
        if isinstance(ch, (bool, np.bool_)) or not isinstance(ch, numbers.Integral):
            raise InputError(f"color channels must be integers in 0..255, got {ch!r} in {val!r}")
        if not 0 <= int(ch) <= 255:
            raise InputError(f"color channel out of range 0..255: {int(ch)} in {val!r}")
        out.append(int(ch))
    return (out[0], out[1], out[2])


_SAFE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def _as_colors(palette) -> list[RGB]:
    """Unique colors (first-seen order) from a palette path/name, an (N, 3) array or a color list."""
    return [tuple(int(v) for v in row) for row in palette_colors(palette)]


def _colors_for(palette, param: str) -> list[RGB]:
    """:func:`_as_colors`, reporting a bad palette as ``error.param == param``."""
    try:
        return _as_colors(palette)
    except InputError as exc:
        exc.extra["param"] = param
        raise


def _lch(cols: list[RGB]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    lab = srgb_to_oklab(np.array(cols, dtype=float).reshape(-1, 3))
    chroma = np.hypot(lab[:, 1], lab[:, 2])
    hue = np.degrees(np.arctan2(lab[:, 2], lab[:, 1])) % 360.0
    return lab[:, 0], chroma, hue


def _ramp_is_neutral(ramp: list[RGB]) -> bool:
    _, c, _ = _lch(ramp)
    return float(c.mean()) < NEUTRAL_CHROMA


def _ramp_hue(ramp: list[RGB]) -> float:
    _, c, h = _lch(ramp)
    w = c + 1e-6
    rad = np.radians(h)
    return float(np.degrees(math.atan2((np.sin(rad) * w).sum(), (np.cos(rad) * w).sum())) % 360.0)


def _hue_dist(a: float, b: float) -> float:
    d = abs(a - b) % 360.0
    return min(d, 360.0 - d)


def ramp_groups(palette) -> list[list[RGB]]:
    """Partition non-black palette colors into coherent ramps sorted dark -> light by OKLab lightness.

    Low-chroma colors form one neutral ramp (listed first). Chromatic colors are walked in hue order
    starting after the widest hue gap; a new ramp starts whenever the hue jumps more than
    :data:`HUE_GAP` degrees or the ramp would span more than :data:`MAX_RAMP_SPAN` degrees.
    """
    cols = [c for c in _as_colors(palette) if c != BLACK]
    if not cols:
        return []
    L, C, H = _lch(cols)
    lum = {c: float(L[i]) for i, c in enumerate(cols)}
    neutral = [c for i, c in enumerate(cols) if C[i] < NEUTRAL_CHROMA]
    chrom = sorted((i for i in range(len(cols)) if C[i] >= NEUTRAL_CHROMA), key=lambda i: (H[i], L[i]))
    groups: list[list[RGB]] = []
    if neutral:
        groups.append(neutral)
    if chrom:
        n = len(chrom)
        hues = [float(H[i]) for i in chrom]
        gaps = [((hues[(k + 1) % n] - hues[k]) % 360.0) if n > 1 else 360.0 for k in range(n)]
        start = (int(np.argmax(gaps)) + 1) % n
        order = [chrom[(start + k) % n] for k in range(n)]
        cur = [order[0]]
        for j in order[1:]:
            gap = (float(H[j]) - float(H[cur[-1]])) % 360.0
            span = (float(H[j]) - float(H[cur[0]])) % 360.0
            if gap > HUE_GAP or span > MAX_RAMP_SPAN:
                groups.append([cols[i] for i in cur])
                cur = [j]
            else:
                cur.append(j)
        groups.append([cols[i] for i in cur])
    return [sorted(g, key=lambda c: (lum[c], c)) for g in groups]


#: Chromaticity link distances for :func:`color_families`: log-chroma ratio and hue (degrees).
_FAMILY_LOG_CHROMA = 0.5
_FAMILY_HUE = 30.0
#: Below this chroma a color's hue barely shows, so hue differences count less (linearly).
_HUE_VISIBLE_CHROMA = 0.05


def _chroma_hue_distance(c1: float, h1: float, c2: float, h2: float) -> float:
    """How different two colors' chromaticities look, ignoring lightness (1.0 = a different family).

    Chroma is compared as a ratio (a tinted grey and a saturated color of the same hue are far apart),
    hue only as far as both colors are chromatic enough to show it.
    """
    dc = abs(math.log((c1 + 0.02) / (c2 + 0.02))) / _FAMILY_LOG_CHROMA
    dh = _hue_dist(h1, h2) / _FAMILY_HUE * min(1.0, min(c1, c2) / _HUE_VISIBLE_CHROMA)
    return math.hypot(dc, dh)


def color_families(colors) -> list[list[RGB]]:
    """Group colors into material families (each sorted dark -> light), tinted greys apart from hues.

    Unlike :func:`ramp_groups` (hue only), two colors join one family when their chromaticity is
    close (:func:`_chroma_hue_distance` below 1, single linkage): bluish steel greys and a saturated
    blue cloak of the same hue stay two families, and a highlight that shifts hue along its ramp stays
    with it. `#000000` is left out. Families are ordered by mean chroma (most neutral first).
    """
    cols = [c for c in dict.fromkeys(tuple(int(v) for v in c[:3]) for c in colors) if c != BLACK]
    if not cols:
        return []
    L, C, H = _lch(cols)
    n = len(cols)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        for j in range(i + 1, n):
            if _chroma_hue_distance(float(C[i]), float(H[i]), float(C[j]), float(H[j])) < 1.0:
                parent[find(i)] = find(j)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    fams = [sorted(g, key=lambda i: (float(L[i]), cols[i])) for g in groups.values()]
    fams.sort(key=lambda g: (float(np.mean(C[g])), float(L[g[0]]), cols[g[0]]))
    return [[cols[i] for i in g] for g in fams]


def _signature(ramp: list[RGB]) -> tuple[float, float, float, float]:
    """`(mean chroma, chroma-weighted mean hue, min L, max L)` of a ramp."""
    L, C, H = _lch(ramp)
    w = C + 1e-6
    rad = np.radians(H)
    hue = float(np.degrees(math.atan2((np.sin(rad) * w).sum(), (np.cos(rad) * w).sum())) % 360.0)
    return float(C.mean()), hue, float(L.min()), float(L.max())


#: Declared ramp names that hold a palette's neutral materials (armor, stone, greys), most specific first.
NEUTRAL_RAMP_NAMES = ("metal", "steel", "iron", "silver", "neutral", "grey", "gray", "stone", "tech")
#: A source family whose mean chroma is under this is a neutral material (steel, stone, fur greys).
NEUTRAL_FAMILY_CHROMA = 0.055


_BUNDLED_BY_COLORS: dict[frozenset, str] | None = None


def _bundled_palette_for(colors) -> str | None:
    """The bundled palette whose color set is exactly `colors` (black ignored), else None, so a color
    list read from a bundled palette keeps that palette's ``#ramp`` declarations."""
    global _BUNDLED_BY_COLORS
    if _BUNDLED_BY_COLORS is None:
        from .pixelize import resolve_palette

        table: dict[frozenset, str] = {}
        folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "palettes")
        for f in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            if f.endswith(".gpl"):
                try:
                    key = frozenset(c for c in _as_colors(resolve_palette(os.path.join(folder, f))) if c != BLACK)
                except (InputError, OSError):
                    continue
                table.setdefault(key, os.path.join(folder, f))
        _BUNDLED_BY_COLORS = table
    try:
        key = frozenset(c for c in _as_colors(colors) if c != BLACK)
    except InputError:
        return None
    return _BUNDLED_BY_COLORS.get(key)


def _declared(palette) -> dict[str, list[RGB]]:
    """A palette's ``#ramp`` declarations; a color list that is exactly a bundled palette's colors
    uses that palette's (so a name, its path and its color list recolor identically)."""
    from .ramps import declared_ramps

    if not isinstance(palette, (str, os.PathLike)):
        palette = _bundled_palette_for(palette)
        if palette is None:
            return {}
    try:
        return declared_ramps(palette)
    except InputError:
        return {}


def destination_ramps(palette) -> list[list[RGB]]:
    """The ramps a recolor may pair source materials with, each sorted dark -> light: the palette's
    ``#ramp`` declarations (each distinct color set once, the ``shadow`` contour ramp left out) when
    it has any, else :func:`color_families` of its colors."""
    out: list[list[RGB]] = []
    seen: set[frozenset] = set()
    for name, ramp in _declared(palette).items():
        if name == "shadow":
            continue
        ramp = [tuple(int(v) for v in c) for c in ramp if tuple(c) != BLACK]
        key = frozenset(ramp)
        if len(key) and key not in seen:
            seen.add(key)
            out.append(sorted(dict.fromkeys(ramp), key=lambda c: (float(_lch([c])[0][0]), c)))
    return out or color_families(_as_colors(palette))


def _neutral_ramps(palette, ramps: list[list[RGB]]) -> list[int]:
    """Indices of `ramps` the palette declares as a neutral material (metal, neutral, stone, ...)."""
    declared = _declared(palette)
    keys = [frozenset(tuple(int(v) for v in c) for c in declared[n] if tuple(c) != BLACK)
            for n in NEUTRAL_RAMP_NAMES if n in declared]
    out: list[int] = []
    for k in keys:
        for j, r in enumerate(ramps):
            if frozenset(r) == k and j not in out:
                out.append(j)
    return out


def _shared_darks(palette, dst: list[RGB]) -> set[RGB]:
    """Colors every material may use for its deepest shadows: the declared ``shadow`` ramp, else the
    destination colors within 0.08 L of its darkest."""
    shadow = [tuple(int(v) for v in c) for c in _declared(palette).get("shadow", []) if tuple(c) != BLACK]
    if shadow:
        return set(shadow) & set(dst)
    L, _, _ = _lch(dst)
    return {c for i, c in enumerate(dst) if L[i] <= float(L.min()) + 0.08}


#: Lightness error (OKLab L) at which the value cost switches from quadratic to linear (Huber).
VALUE_SIGMA = 0.1
#: Cost of mapping a color outside the destination ramp its family was paired with (plus how far the
#: color's chromaticity is from the family's).
OFF_RAMP_COST = 2.5
#: Cost of borrowing one of the palette's shared shadow colors below the paired ramp.
SHADOW_COST = 0.4
#: Cost of merging two neighbouring shades of one family onto the same destination color.
MERGE_COST = 0.35
#: Cost of a second source family sharing a destination ramp another family already took.
SHARE_COST = 2.5
#: Cost of pairing a saturated family (mean chroma at least SATURATED_FAMILY_CHROMA) with a grey ramp.
SATURATED_FAMILY_CHROMA = 0.09
DESATURATE_COST = 2.0


def _value_cost(delta: float) -> float:
    x = abs(delta) / VALUE_SIGMA
    return x * x if x <= 1.0 else 2.0 * x - 1.0


def _pair_families(src_fams: list[list[RGB]], dst_ramps: list[list[RGB]], want, neutral_ramps: list[int]) -> list[int]:
    """Pair every source family with a destination ramp: neutrality and hue first, then lightness
    coverage, preferring distinct ramps for distinct families (greedy, most neutral family first).

    A neutral family (mean chroma under :data:`NEUTRAL_FAMILY_CHROMA`) only considers the ramps the
    palette declares as metal / neutral / stone when it declares any."""
    d_sig = [_signature(r) for r in dst_ramps]
    used: dict[int, int] = {}
    used_cols: set[RGB] = set()
    pairs: list[int] = [0] * len(src_fams)
    order = sorted(range(len(src_fams)), key=lambda k: (k != 0, -len(src_fams[k]), k))
    for k in order:
        fam = src_fams[k]
        cs, hs, l0, l1 = _signature(fam)
        w0, w1 = want(l0), want(l1)
        cands = range(len(dst_ramps))
        if cs < NEUTRAL_FAMILY_CHROMA and neutral_ramps:
            cands = neutral_ramps
        best = None
        for j in cands:
            cd, hd, d0, d1 = d_sig[j]
            cost = _chroma_hue_distance(cs, hs, cd, hd)
            # Darks can come from the shared shadow colors; a ramp that misses the lights costs more.
            cost += (0.5 * max(0.0, d0 - w0) + max(0.0, w1 - d1)) / 0.2
            cost += 0.3 * max(0, min(len(fam), 3) - len(dst_ramps[j]))
            if cs >= SATURATED_FAMILY_CHROMA and cd < NEUTRAL_FAMILY_CHROMA:
                cost += DESATURATE_COST  # a saturated material turning grey loses the sprite's color
            if j in used:
                cost += SHARE_COST * used[j]
            elif used_cols & set(dst_ramps[j]):
                cost += 0.5 * SHARE_COST
            key = (cost, j)
            if best is None or key < best:
                best = key
        j = best[1]
        pairs[k] = j
        used[j] = used.get(j, 0) + 1
        used_cols |= set(dst_ramps[j])
    return pairs


#: Lightness inversions between two materials up to this much (OKLab L) are free; beyond it they cost
#: quadratically, and above :data:`MAX_INVERSION` they are not allowed.
FREE_INVERSION = 0.05
MAX_INVERSION = 0.2


def _family_dp(rows: list[int], cost: np.ndarray, dL: np.ndarray, ties: list[bool]) -> list[int]:
    """Cheapest destination index per row (rows sorted dark -> light, one family) whose lightness
    never decreases; `ties[i]` forces row i to the lightness of row i-1; merging two rows onto one
    color costs :data:`MERGE_COST`."""
    INF = float("inf")
    n, m = len(rows), cost.shape[1]
    dp = np.full((n, m), INF)
    back = np.zeros((n, m), dtype=int)
    dp[0] = cost[rows[0]]
    for i in range(1, n):
        for j in range(m):
            best, arg = INF, -1
            for p in range(m):
                if dp[i - 1, p] == INF or dL[p] > dL[j] + 1e-12 or (ties[i] and abs(dL[p] - dL[j]) > 1e-12):
                    continue
                v = dp[i - 1, p] + (MERGE_COST if p == j else 0.0)
                if v < best:
                    best, arg = v, p
            if arg >= 0:
                dp[i, j] = best + cost[rows[i], j]
                back[i, j] = arg
    j = int(np.argmin(dp[n - 1]))
    picks = [j]
    for i in range(n - 1, 0, -1):
        j = int(back[i, j])
        picks.append(j)
    return picks[::-1]


def _inversion_cost(inv: float) -> float:
    if inv <= FREE_INVERSION:
        return 0.0
    if inv > MAX_INVERSION:
        return 1e6
    return ((inv - FREE_INVERSION) / 0.07) ** 2


def _assign_monotone(order: list[RGB], s_lum: dict, fam_of: dict, n_fams: int, cost: np.ndarray,
                     dL: np.ndarray, rounds: int = 6) -> list[int]:
    """Choose a destination index for every source color (`order`, dark -> light).

    Within a family the mapped lightness never decreases (exact, by dynamic programming); between
    families a darker color may land lighter than a lighter one by at most :data:`MAX_INVERSION`
    (small inversions are free, larger ones costly). Solved family by family, each pass re-solving one
    family against the others' current colors until nothing changes.
    """
    rows_of = [[k for k, c in enumerate(order) if fam_of[c] == f] for f in range(n_fams)]
    ties_of = [[i > 0 and abs(s_lum[order[r]] - s_lum[order[rows[i - 1]]]) < 1e-9 for i, r in enumerate(rows)]
               for rows in rows_of]
    pick = [-1] * len(order)
    fam_order = sorted(range(n_fams), key=lambda f: (-len(rows_of[f]), f))
    for rnd in range(rounds):
        changed = False
        for f in fam_order:
            rows = rows_of[f]
            if not rows:
                continue
            extra = np.zeros_like(cost)
            others = [k for k in range(len(order)) if fam_of[order[k]] != f and pick[k] >= 0]
            if others:
                o_src = np.array([s_lum[order[k]] for k in others])
                o_dst = np.array([dL[pick[k]] for k in others])
                for r in rows:
                    ls = s_lum[order[r]]
                    darker = o_src < ls - 1e-9
                    lighter = o_src > ls + 1e-9
                    for j in range(cost.shape[1]):
                        inv = np.concatenate([o_dst[darker] - dL[j], dL[j] - o_dst[lighter]])
                        extra[r, j] = sum(_inversion_cost(float(v)) for v in inv if v > FREE_INVERSION)
            picks = _family_dp(rows, cost + extra, dL, ties_of[f])
            for r, j in zip(rows, picks):
                if pick[r] != j:
                    pick[r], changed = j, True
        if not changed and rnd > 0:
            break
    return pick


def recolor_plan(src_palette, dst_palette) -> dict:
    """The full :func:`auto_color_map` decision: ``{"mapping", "families", "ramps", "pairs"}``.

    `families` are the source material families (:func:`color_families`), `ramps` the destination
    ramps (:func:`destination_ramps`) and `pairs[k]` the index of the ramp family `k` was paired with.
    """
    src = [c for c in _as_colors(src_palette) if c != BLACK]
    dst = sorted({c for c in _as_colors(dst_palette) if c != BLACK}, key=lambda c: (float(_lch([c])[0][0]), c))
    if not dst:
        raise InputError("destination palette has no non-black colors", param="target_palette")
    if not src:
        return {"mapping": {}, "families": [], "ramps": [], "pairs": []}
    dst_set = set(dst)
    dst_ramps = [[c for c in r if c in dst_set] for r in destination_ramps(dst_palette)]
    dst_ramps = [r for r in dst_ramps if r] or [list(dst)]
    sL, _, _ = _lch(src)
    s_lum = {c: float(sL[i]) for i, c in enumerate(src)}
    lo, hi = float(sL.min()), float(sL.max())
    dL, dC, dH = _lch(dst)
    d_lo, d_hi = float(dL.min()), float(dL.max())

    def want(l: float) -> float:
        pos = (l - lo) / (hi - lo) if hi - lo > 1e-9 else 0.5
        return d_lo + pos * (d_hi - d_lo)

    fams = color_families(src)
    fam_of = {c: k for k, f in enumerate(fams) for c in f}
    pairs = _pair_families(fams, dst_ramps, want, _neutral_ramps(dst_palette, dst_ramps))
    in_ramp = [set(dst_ramps[pairs[k]]) for k in range(len(fams))]
    ramp_lo = [min(float(_lch([c])[0][0]) for c in dst_ramps[pairs[k]]) for k in range(len(fams))]
    fam_sig = [_signature(f) for f in fams]
    darks = _shared_darks(dst_palette, dst)

    order = sorted(src, key=lambda c: (s_lum[c], c))
    n, m = len(order), len(dst)
    cost = np.zeros((n, m))
    for k, c in enumerate(order):
        f = fam_of[c]
        fc, fh = fam_sig[f][0], fam_sig[f][1]
        w = want(s_lum[c])
        for j, d in enumerate(dst):
            v = _value_cost(float(dL[j]) - w)
            if d not in in_ramp[f]:
                away = _chroma_hue_distance(fc, fh, float(dC[j]), float(dH[j]))
                if d in darks and float(dL[j]) <= ramp_lo[f] + 1e-9:
                    v += SHADOW_COST + 0.5 * away
                else:
                    v += OFF_RAMP_COST + away
            cost[k, j] = v
    mapped = _assign_monotone(order, s_lum, fam_of, len(fams), cost, dL)
    mapping = {c: dst[mapped[k]] for k, c in enumerate(order)}
    return {"mapping": mapping, "families": fams, "ramps": dst_ramps, "pairs": pairs}


def auto_color_map(src_palette, dst_palette, *, lightness_order: bool = False) -> dict[RGB, RGB]:
    """Deterministically map each non-black `src_palette` color onto a non-black `dst_palette` color.

    Materials keep their identity and the sprite keeps its value structure (:func:`recolor_plan`):

    1. Source colors are grouped into material families (:func:`color_families`: tinted greys such
       as steel apart from saturated hues), the destination into ramps (its ``#ramp`` declarations,
       else its color families: :func:`destination_ramps`).
    2. Each family is paired with one destination ramp by **neutrality and hue** first -- a neutral
       family (armor, stone, grey fur) with the ramp the palette declares as metal / neutral / stone,
       else with the closest-tinted ramp -- then by how well the ramp covers the family's lightness
       range; distinct families prefer distinct ramps.
    3. Every color then takes a color of its paired ramp at its lightness position (the source's
       lightness range stretched onto the destination's), choosing the whole mapping at once so that
       **a lighter source color never lands darker than a darker one** (value order across the whole
       sprite) and shades of one family stay distinct where the ramp allows. Deep shadows may borrow
       the palette's shared shadow colors; any other color leaves its ramp only when the ramp cannot
       hold its value.

    `lightness_order` is kept for API compatibility: inferred sprite colors and an explicit source
    palette are mapped the same way. `#000000` is never a source or target (the outer outline is
    preserved separately).
    """
    del lightness_order  # one algorithm for inferred colors and explicit palettes
    return recolor_plan(src_palette, dst_palette)["mapping"]


def _pack(rgb: np.ndarray) -> np.ndarray:
    rgb = np.asarray(rgb, dtype=np.int64)
    return (rgb[..., 0] << 16) | (rgb[..., 1] << 8) | rgb[..., 2]


def apply_color_map(im: Image.Image, mapping: dict, preserve_black: bool = True) -> Image.Image:
    """Exact pixel-for-pixel remap of opaque pixels through `mapping` (alpha untouched, no dithering).

    Colors missing from `mapping` keep their value, so the result never contains a color that is
    neither an original color nor a mapping target. With `preserve_black` `#000000` is never remapped.
    """
    arr = np.array(im.convert("RGBA"))
    norm: dict[RGB, RGB] = {}
    for k, v in (mapping or {}).items():
        src, dst = _parse_rgb(k), _parse_rgb(v)
        if preserve_black and src == BLACK:
            continue
        norm[src] = dst
    if not norm:
        return Image.fromarray(arr, "RGBA")
    rgb = arr[..., :3]
    opaque = arr[..., 3] > 0
    packed = _pack(rgb)
    keys = np.array([(r << 16) | (g << 8) | b for r, g, b in norm], dtype=np.int64)
    vals = np.array(list(norm.values()), dtype=np.uint8)
    order = np.argsort(keys)
    keys, vals = keys[order], vals[order]
    idx = np.clip(np.searchsorted(keys, packed), 0, len(keys) - 1)
    hit = opaque & (keys[idx] == packed)
    arr[hit, :3] = vals[idx[hit]]
    return Image.fromarray(arr, "RGBA")


def _opaque_colors(im: Image.Image) -> set[RGB]:
    arr = np.asarray(im.convert("RGBA"))
    px = arr[..., :3][arr[..., 3] > 0]
    if not len(px):
        return set()
    return {(int(c[0]), int(c[1]), int(c[2])) for c in np.unique(px.reshape(-1, 3), axis=0)}


def collect_sprite_paths(inputs) -> list[str]:
    """Expand a PNG path, a directory of PNGs, or a list of either into a de-duplicated path list."""
    items = [inputs] if isinstance(inputs, (str, os.PathLike)) else list(inputs)
    paths: list[str] = []
    for raw in items:
        p = str(raw)
        if os.path.isdir(p):
            paths.extend(sorted(glob.glob(os.path.join(glob.escape(p), "*.png"))))
        elif os.path.isfile(p):
            paths.append(p)
        else:
            raise NotFoundError(f"input not found: {p}", path=p)
    if not paths:
        raise NotFoundError("no PNG sprites found to recolor")
    return list(dict.fromkeys(paths))


def sprite_colors(paths_or_images) -> list[RGB]:
    """Unique opaque non-black colors across sprites, sorted dark -> light (OKLab L)."""
    seen: dict[RGB, None] = {}
    for item in paths_or_images:
        if isinstance(item, Image.Image):
            arr = np.asarray(item.convert("RGBA"))
        else:
            with Image.open(item) as im:
                arr = np.asarray(im.convert("RGBA"))
        px = arr[..., :3][arr[..., 3] >= 128]
        for c in np.unique(px.reshape(-1, 3), axis=0) if len(px) else []:
            t = (int(c[0]), int(c[1]), int(c[2]))
            if t != BLACK:
                seen[t] = None
    cols = list(seen)
    if not cols:
        return []
    L, _, _ = _lch(cols)
    return [cols[i] for i in np.lexsort((np.arange(len(cols)), L))]


def load_color_map(color_map) -> dict[RGB, RGB]:
    """Normalize a `{"#rrggbb": "#rrggbb"}` dict, a JSON file of one (optionally under `"mapping"`)."""
    if isinstance(color_map, (str, os.PathLike)):
        with open(color_map, encoding="utf-8") as fh:
            color_map = json.load(fh)
    if isinstance(color_map, dict) and isinstance(color_map.get("mapping"), dict):
        color_map = color_map["mapping"]
    if not isinstance(color_map, dict):
        raise InputError("color map must be a JSON object of {\"#rrggbb\": \"#rrggbb\"}", param="color_map")
    out: dict[RGB, RGB] = {}
    try:
        for k, v in color_map.items():
            out[_parse_rgb(k)] = _parse_rgb(v)
    except InputError as exc:
        exc.extra.setdefault("param", "color_map")
        raise
    return out


def _hex_map(mapping: dict[RGB, RGB]) -> dict[str, str]:
    return {_hex(k): _hex(v) for k, v in mapping.items()}


def recolor_sprites(
    inputs,
    out_dir: str,
    source_palette: str | None = None,
    target_palette: str | None = None,
    color_map: dict | str | None = None,
    name: str | None = None,
) -> dict:
    """Recolor one PNG, a directory of PNGs, or a list of PNGs into `out_dir`; return a JSON report.

    `color_map` (a dict or JSON file of `{"#rrggbb": "#rrggbb"}`) wins; otherwise the mapping is
    :func:`auto_color_map` from `source_palette` (default: the sprites' own opaque non-black colors) to
    `target_palette`. Output files keep their stem, suffixed with `_<name>` when `name` is given.
    """
    from_palette, to_palette = source_palette, target_palette
    if name is not None:
        validate_output_name(name, "recolor name")
    paths = collect_sprite_paths(inputs)
    # Plan every output path before writing anything: two inputs sharing a stem (a/hero.png,
    # b/hero.png) must not silently overwrite each other, and no output may clobber any input.
    dsts = [os.path.join(out_dir, f"{os.path.splitext(os.path.basename(p))[0]}_{name}.png" if name
                         else f"{os.path.splitext(os.path.basename(p))[0]}.png") for p in paths]
    abs_dsts = [os.path.realpath(d) for d in dsts]
    abs_srcs = {os.path.realpath(p) for p in paths}
    if len(set(abs_dsts)) != len(abs_dsts):
        dupes = sorted({d for d in dsts if dsts.count(d) > 1})
        raise InputError(f"recolor outputs collide ({', '.join(dupes)}): inputs share a filename stem; "
                         "recolor them into separate out_dirs", param="inputs")
    clobber = sorted(set(abs_dsts) & abs_srcs)
    if clobber:
        raise InputError(f"refusing to overwrite source sprite(s) {', '.join(clobber)}; "
                         "choose another out_dir or a name", param="out_dir")
    dst_cols = _colors_for(to_palette, "target_palette") if to_palette else None
    if color_map is not None:
        mapping = load_color_map(color_map)
        mode = "explicit"
    else:
        if not to_palette:
            raise InputError("recolor needs a target palette (target_palette) or an explicit color_map", param="target_palette")
        src = _colors_for(from_palette, "source_palette") if from_palette else sprite_colors(paths)
        if not src:
            raise InputError("source sprites have no opaque non-black colors to recolor", param="source_palette" if from_palette else "inputs")
        # Colors inferred from the sprites are mostly single-color "ramps": map those by lightness so
        # the sprite's luminance order survives (an explicit source palette keeps ramp pairing).
        mapping = auto_color_map(src, to_palette, lightness_order=not from_palette)
        mode = "auto"
    dst_set = set(dst_cols) | {BLACK} if to_palette else None

    os.makedirs(out_dir, exist_ok=True)
    files: list[str] = []
    unmapped: set[RGB] = set()
    off_palette = 0
    for p, dst in zip(paths, dsts):
        with Image.open(p) as im:
            src_im = im.convert("RGBA")
        out = apply_color_map(src_im, mapping)
        unmapped |= {c for c in _opaque_colors(src_im) if c not in mapping and c != BLACK}
        if dst_set is not None:
            bad = [c for c in _opaque_colors(out) if c not in dst_set]
            if bad:
                arr = np.asarray(out)
                hit = np.isin(_pack(arr[..., :3]), _pack(np.array(bad))) & (arr[..., 3] > 0)
                off_palette += int(hit.sum())
        out.save(dst)
        files.append(dst)
    return {
        "out_dir": out_dir,
        "files": files,
        "count": len(files),
        "mode": mode,
        "source_palette": from_palette,
        "target_palette": to_palette,
        "name": name,
        "mapping": _hex_map(mapping),
        "unmapped_colors": sorted(_hex(c) for c in unmapped),
        "off_palette_pixels": off_palette if dst_set is not None else None,
    }


# ---------------------------------------------------------------------------
# Godot 4 palette-swap shader
# ---------------------------------------------------------------------------

def _gd_str(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def build_palette_shader(color_count: int, variant_count: int) -> str:
    """Godot 4 canvas_item shader: exact-match row 0 of `palette_tex`, output row `variant_index`.

    The sprite texel is read with ``texelFetch`` (never filtered), so the swap is exact and crisp under
    any texture filter, and the result is multiplied by the node's ``modulate`` / ``self_modulate``.
    """
    return f"""shader_type canvas_item;

// Mode 8 palette swap: row 0 of palette_tex holds the source palette ({color_count} colors), rows
// 1..{variant_count} hold the variant palettes. variant_index 0 keeps the original colors. Pixels that
// match no source color, transparent pixels and the #000000 outline pass through unchanged.
// The texel is fetched unfiltered, so the swap is exact under any texture filter; modulate and
// self_modulate still tint the result.
uniform sampler2D palette_tex : filter_nearest;
uniform int variant_index = 0;
// match_tolerance ~0.5/255: colors one 8-bit step apart never collide.
uniform float match_tolerance = 0.002;

const int COLOR_COUNT = {color_count};
const int ROW_COUNT = {variant_count + 1};

varying vec4 v_modulate;

void vertex() {{
	v_modulate = COLOR;
}}

void fragment() {{
	ivec2 size = textureSize(TEXTURE, 0);
	ivec2 texel = clamp(ivec2(floor(UV * vec2(size))), ivec2(0), size - ivec2(1));
	vec4 src = texelFetch(TEXTURE, texel, 0);
	vec3 rgb = src.rgb;
	if (src.a > 0.0 && max(src.r, max(src.g, src.b)) > 0.0) {{
		int row = clamp(variant_index, 0, ROW_COUNT - 1);
		for (int i = 0; i < COLOR_COUNT; i++) {{
			vec3 key = texelFetch(palette_tex, ivec2(i, 0), 0).rgb;
			if (distance(key, src.rgb) < match_tolerance) {{
				rgb = texelFetch(palette_tex, ivec2(i, row), 0).rgb;
				break;
			}}
		}}
	}}
	COLOR = vec4(rgb, src.a) * v_modulate;
}}
"""


def build_palette_material(shader_res_path: str, palette_res_path: str, variant_index: int = 0) -> str:
    """A Godot 4 `ShaderMaterial` `.tres` wiring the shader to its palette lookup texture (paths relative
    to the `.tres` or `res://`, :func:`mode8.godot_paths.check_ref`)."""
    check_ref(shader_res_path, param="shader_res_path")
    check_ref(palette_res_path, param="palette_res_path")
    return "\n".join([
        '[gd_resource type="ShaderMaterial" load_steps=3 format=3]',
        "",
        f'[ext_resource type="Shader" path="{_gd_str(shader_res_path)}" id="1_shader"]',
        f'[ext_resource type="Texture2D" path="{_gd_str(palette_res_path)}" id="2_palettes"]',
        "",
        "[resource]",
        'shader = ExtResource("1_shader")',
        'shader_parameter/palette_tex = ExtResource("2_palettes")',
        f"shader_parameter/variant_index = {int(variant_index)}",
        "shader_parameter/match_tolerance = 0.002",
        "",
    ])


def export_palette_shader(
    src_palette,
    variant_palettes: dict,
    out_dir: str,
    name: str = "sprite",
    godot_res_prefix: str | None = None,
    *,
    lightness_order: bool = False,
) -> dict:
    """Write `<name>_palettes.png`, `<name>_palette_swap.gdshader` and `<name>_palette_swap.tres`.

    The lookup texture is `N_colors` wide and `1 + N_variants` tall: row 0 is the non-black source
    palette, row `i` the source colors mapped (:func:`auto_color_map`, or an explicit color-map dict)
    onto the `i`-th variant. Set the material's `variant_index` to switch palettes at runtime.
    The rows equal :func:`recolor_sprites`'s mapping for the same colors (`lightness_order` is accepted
    for compatibility and changes nothing: :func:`auto_color_map`).
    """
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_\-]*", name or ""):
        raise InputError(f"invalid export name {name!r}", param="name")
    prefix = normalize_prefix(godot_res_prefix)
    src = [c for c in _colors_for(src_palette, "source_palette") if c != BLACK]
    if not src:
        raise InputError("source palette has no non-black colors", param="source_palette")
    if not variant_palettes:
        raise InputError("export_palette_shader needs at least one variant palette", param="variants")
    rows: list[list[RGB]] = [src]
    variants: list[str] = []
    mappings: dict[str, dict[str, str]] = {}
    for vname, vpal in variant_palettes.items():
        if isinstance(vpal, dict):
            explicit = load_color_map(vpal)
            mapping = {c: explicit.get(c, c) for c in src}
        else:
            mapping = auto_color_map(src, vpal, lightness_order=lightness_order)
        rows.append([mapping.get(c, c) for c in src])
        variants.append(str(vname))
        mappings[str(vname)] = _hex_map({c: mapping.get(c, c) for c in src})

    tex = np.zeros((len(rows), len(src), 4), dtype=np.uint8)
    for y, row in enumerate(rows):
        tex[y, :, :3] = np.array(row, dtype=np.uint8)
        tex[y, :, 3] = 255
    os.makedirs(out_dir, exist_ok=True)
    tex_path = os.path.join(out_dir, f"{name}_palettes.png")
    shader_path = os.path.join(out_dir, f"{name}_palette_swap.gdshader")
    mat_path = os.path.join(out_dir, f"{name}_palette_swap.tres")
    Image.fromarray(tex, "RGBA").save(tex_path)
    _fsio.write_text(shader_path, build_palette_shader(len(src), len(variants)))
    _fsio.write_text(mat_path, build_palette_material(
        godot_ref(shader_path, referrer=mat_path, prefix=prefix, root=out_dir),
        godot_ref(tex_path, referrer=mat_path, prefix=prefix, root=out_dir)))
    return {
        "name": name,
        "out_dir": out_dir,
        "shader": shader_path,
        "palette_tex": tex_path,
        "material": mat_path,
        "files": [tex_path, shader_path, mat_path],
        "variants": variants,
        "variant_index": {v: i + 1 for i, v in enumerate(variants)},
        "colors": len(src),
        "source_colors": [_hex(c) for c in src],
        "texture_size": [len(src), len(rows)],
        "mappings": mappings,
    }


__all__ = [
    "apply_color_map",
    "auto_color_map",
    "build_palette_material",
    "build_palette_shader",
    "collect_sprite_paths",
    "export_palette_shader",
    "load_color_map",
    "ramp_groups",
    "recolor_sprites",
    "sprite_colors",
]
