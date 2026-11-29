"""mode8.ramps: named material ramps (stone, wood, skin, ...) for every palette.

A *ramp* is a short dark -> light run of colors that shades one material: shadow, midtones, light.
Procedural art (tiles, props, drafts, UI) picks colors by material name, so bricks stay brick-colored
on every palette instead of borrowing whichever colors happen to sit at the right luminance rank.

Palette metadata
----------------
A ``.gpl`` file may declare its ramps on comment lines (GIMP ignores them, so the file stays a valid
GIMP palette)::

    #ramp stone: 6 7 8 9
    #ramp wood: 31 32 16

The name is a material (see :data:`MATERIALS`; aliases such as ``grass`` -> ``foliage`` resolve), or
``*`` for the ramp every undeclared material uses (tiny palettes such as a 4-shade handheld). The
numbers are 1-based positions in the file's color list (the "Color N" numbering), dark -> light. A
color may belong to several ramps.

Palettes without declarations (and color lists) get ramps derived automatically: palette colors are
compared with the material's reference chromaticity in OKLab, the closest family is kept, and the
requested number of tones is chosen across its lightness range. Ramps never contain ``#000000``,
which Mode 8 reserves for the 1px outer outline.
"""
from __future__ import annotations

import math
import os
import re

import numpy as np

from .errors import InputError

RGB = tuple[int, int, int]
BLACK: RGB = (0, 0, 0)

RAMP_RE = re.compile(r"^\s*#\s*ramp\s+([a-z0-9_]+|\*)\s*:\s*([0-9 \t,]+)\s*$", re.IGNORECASE)
_NUM_LINE = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\d+)")
_HEX_LINE = re.compile(r"^\s*#?([0-9a-fA-F]{6})\b")

# Canonical materials. `default` is Mode 8's own hue-shifted ramp (dark -> light) used when no palette
# is given; it is also the reference the auto-derivation matches palette colors against.
MATERIALS: dict[str, dict] = {
    "stone": {"default": [(38, 35, 54), (62, 65, 85), (92, 99, 117), (129, 138, 151), (176, 185, 193)],
              "aliases": ["rock", "masonry", "cobble", "slate"]},
    "brick": {"default": [(71, 32, 37), (112, 50, 45), (155, 76, 56), (189, 111, 78), (217, 154, 119)],
              "aliases": ["clay", "terracotta"]},
    "wood": {"default": [(58, 33, 28), (93, 55, 39), (132, 83, 51), (167, 115, 70), (202, 154, 101)],
             "aliases": ["timber", "plank", "bark"]},
    "metal": {"default": [(44, 43, 65), (72, 79, 102), (108, 120, 141), (153, 166, 180), (208, 217, 222)],
              "aliases": ["steel", "iron", "silver"]},
    "gold": {"default": [(107, 57, 12), (160, 97, 8), (207, 144, 28), (237, 193, 90), (249, 232, 171)],
             "aliases": ["brass", "bronze", "coin"]},
    "flame": {"default": [(141, 26, 28), (199, 64, 7), (234, 119, 25), (253, 174, 79), (250, 231, 179)],
              "aliases": ["fire", "ember", "lava", "torch"], "emissive": True},
    "foliage": {"default": [(18, 63, 44), (40, 96, 55), (75, 133, 62), (121, 169, 70), (171, 205, 98)],
                "aliases": ["grass", "leaf", "leaves", "plant", "moss"]},
    "earth": {"default": [(61, 40, 34), (94, 63, 48), (128, 90, 62), (163, 122, 82), (194, 157, 112)],
              "aliases": ["dirt", "soil", "mud"]},
    "sand": {"default": [(122, 92, 71), (163, 126, 88), (196, 161, 110), (221, 197, 143), (242, 228, 184)],
             "aliases": ["desert", "beach"]},
    "water": {"default": [(24, 42, 90), (31, 77, 135), (47, 116, 170), (82, 159, 202), (148, 206, 232)],
              "aliases": ["sea", "river", "liquid_blue"]},
    "ice": {"default": [(75, 97, 151), (105, 139, 185), (146, 182, 214), (188, 217, 235), (232, 244, 250)],
            "aliases": ["snow", "frost"]},
    "tech": {"default": [(34, 34, 50), (55, 60, 80), (81, 91, 111), (114, 126, 143), (153, 166, 180)],
             "aliases": ["hull", "panel", "scifi"]},
    "energy": {"default": [(5, 93, 126), (12, 143, 168), (30, 197, 207), (113, 235, 231), (205, 253, 245)],
               "aliases": ["glow", "neon", "plasma"], "emissive": True},
    "magic": {"default": [(55, 36, 109), (92, 60, 164), (136, 94, 208), (181, 138, 232), (223, 191, 244)],
              "aliases": ["arcane", "mana", "crystal"]},
    "glass": {"default": [(66, 87, 113), (102, 132, 156), (146, 176, 192), (192, 213, 220), (235, 244, 245)],
              "aliases": ["bottle"]},
    "bone": {"default": [(97, 82, 73), (139, 122, 106), (177, 163, 140), (210, 202, 178), (238, 236, 217)],
             "aliases": ["ivory", "skull"]},
    "skin": {"default": [(124, 67, 58), (172, 101, 74), (208, 140, 100), (232, 181, 141), (248, 216, 184)],
             "aliases": ["flesh"]},
    "hair": {"default": [(56, 31, 26), (90, 53, 37), (128, 80, 48), (167, 116, 69), (202, 154, 101)],
             "aliases": []},
    "cloth": {"default": [(41, 43, 68), (60, 70, 104), (83, 102, 140), (118, 142, 174), (164, 186, 208)],
              "aliases": ["fabric", "robe", "tunic"]},
    "cloth_alt": {"default": [(66, 35, 46), (101, 56, 64), (140, 84, 86), (176, 121, 114), (212, 164, 152)],
                  "aliases": ["cloth2", "trim"]},
    "leather": {"default": [(62, 39, 34), (94, 59, 44), (128, 85, 57), (160, 114, 74), (192, 149, 103)],
                "aliases": ["hide"]},
    "blood": {"default": [(80, 21, 42), (130, 24, 48), (183, 38, 46), (221, 81, 57), (240, 141, 106)],
              "aliases": ["red", "ruby", "potion_red"]},
    "neutral": {"default": [(40, 40, 51), (75, 76, 88), (117, 119, 128), (168, 164, 158), (218, 215, 210)],
                "aliases": ["grey", "gray", "ui"]},
    "shadow": {"default": [(17, 16, 28), (30, 29, 45), (44, 43, 63)],
               "aliases": ["contour", "outline"]},
    "sky": {"default": [(67, 95, 167), (87, 132, 196), (115, 167, 215), (158, 199, 228), (207, 229, 243)],
            "aliases": []},
}

_ALIASES: dict[str, str] = {}
for _name, _spec in MATERIALS.items():
    _ALIASES[_name] = _name
    for _a in _spec["aliases"]:
        _ALIASES[_a] = _name


def canonical_material(name: str) -> str | None:
    """The canonical material for `name` (aliases resolve), or None when it is not a known material."""
    return _ALIASES.get(str(name).strip().lower())


# --------------------------------------------------------------------------- OKLab


_M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929],
                [0.2119034982, 0.6806995451, 0.1073969566],
                [0.0883024619, 0.2817188376, 0.6299787005]])
_M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468],
                [1.9779984951, -2.4285922050, 0.4505937099],
                [0.0259040371, 0.7827717662, -0.8086757660]])


def oklab(rgb) -> np.ndarray:
    """(..., 3) sRGB 0..255 -> OKLab (L 0..1)."""
    c = np.asarray(rgb, dtype=float) / 255.0
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    return np.cbrt(lin @ _M1.T) @ _M2.T


def oklch(rgb) -> np.ndarray:
    """(..., 3) sRGB -> (L, C, h in degrees 0..360)."""
    lab = oklab(rgb)
    c = np.hypot(lab[..., 1], lab[..., 2])
    h = np.degrees(np.arctan2(lab[..., 2], lab[..., 1])) % 360.0
    return np.stack([lab[..., 0], c, h], axis=-1)


def hue_delta(a: float, b: float) -> float:
    """Signed shortest hue difference b - a in degrees (-180..180]."""
    return (b - a + 180.0) % 360.0 - 180.0


# --------------------------------------------------------------------------- palette parsing


def _palette_file(palette) -> str | None:
    if isinstance(palette, (str, os.PathLike)):
        from .pixelize import resolve_palette

        return resolve_palette(os.fspath(palette))
    return None


def _file_colors(path: str) -> list[RGB]:
    """Colors in file order (1-based ramp indices refer to this list), duplicates kept."""
    cols: list[RGB] = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if RAMP_RE.match(line):
                continue
            m = _NUM_LINE.match(line)
            if m:
                cols.append(tuple(int(v) for v in m.groups()))
                continue
            m = _HEX_LINE.match(line)
            if m:
                h = m.group(1)
                cols.append((int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)))
    return cols


def declared_ramps(palette) -> dict[str, list[RGB]]:
    """The `#ramp` declarations of a palette file as ``{name: [rgb, ...]}`` (dark -> light).

    Names are returned as written (lowercase). Palettes that are not ``.gpl``/text files, color lists
    and files without declarations return ``{}``. A malformed declaration (index out of range, fewer
    than 2 entries) is an :class:`~mode8.errors.InputError` naming the line.
    """
    path = _palette_file(palette)
    if path is None or path.lower().endswith((".png", ".gif", ".bmp", ".webp")):
        return {}
    cols = _file_colors(path)
    out: dict[str, list[RGB]] = {}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for lineno, line in enumerate(fh, 1):
            m = RAMP_RE.match(line)
            if not m:
                continue
            name = m.group(1).lower()
            idx = [int(t) for t in re.split(r"[\s,]+", m.group(2).strip()) if t]
            if len(idx) < 2:
                raise InputError(f"{path}:{lineno}: ramp '{name}' needs at least 2 colors", param="palette")
            bad = [i for i in idx if not 1 <= i <= len(cols)]
            if bad:
                raise InputError(f"{path}:{lineno}: ramp '{name}' refers to color {bad[0]}, the palette has "
                                 f"{len(cols)} colors", param="palette")
            out[name] = [cols[i - 1] for i in idx]
    return out


def _colors_of(palette) -> list[RGB]:
    from .pixelize import palette_colors

    arr = palette_colors(palette)
    cols = [tuple(int(v) for v in row) for row in arr]
    return [c for c in dict.fromkeys(cols) if c != BLACK]


# --------------------------------------------------------------------------- derivation


def derive_ramps(colors) -> dict[str, list[RGB]]:
    """Group colors into ramps by hue (OKLCh), each ordered dark -> light.

    Near-greys (chroma under 0.035) form ``neutral``; chromatic colors are split into hue families
    wherever two neighbouring hues are more than 28 degrees apart, and a family wider than 60 degrees
    is split again at its widest gap. Families are named ``hue_<degrees>`` after their mean hue.
    """
    cols = [tuple(int(v) for v in c) for c in colors]
    cols = [c for c in dict.fromkeys(cols) if c != BLACK]
    if not cols:
        return {}
    lch = oklch(np.array(cols, dtype=float))
    neutral = [i for i in range(len(cols)) if lch[i, 1] < 0.035]
    chrom = sorted((i for i in range(len(cols)) if lch[i, 1] >= 0.035), key=lambda i: lch[i, 2])
    out: dict[str, list[RGB]] = {}
    if neutral:
        out["neutral"] = [cols[i] for i in sorted(neutral, key=lambda i: lch[i, 0])]
    groups: list[list[int]] = []
    if chrom:
        hues = [lch[i, 2] for i in chrom]
        gaps = [(hues[(k + 1) % len(hues)] - hues[k]) % 360.0 for k in range(len(hues))]
        if len(hues) == 1:
            groups = [chrom]
        else:
            start = int(np.argmax(gaps)) + 1  # begin after the widest gap so no family wraps
            order = [chrom[(start + k) % len(chrom)] for k in range(len(chrom))]
            cur = [order[0]]
            for a, b in zip(order, order[1:]):
                if (lch[b, 2] - lch[a, 2]) % 360.0 > 28.0:
                    groups.append(cur)
                    cur = []
                cur.append(b)
            groups.append(cur)

    def split(g: list[int]) -> list[list[int]]:
        if len(g) < 3:
            return [g]
        span = (lch[g[-1], 2] - lch[g[0], 2]) % 360.0
        if span <= 60.0:
            return [g]
        k = max(range(len(g) - 1), key=lambda j: (lch[g[j + 1], 2] - lch[g[j], 2]) % 360.0)
        return split(g[: k + 1]) + split(g[k + 1:])

    for g in groups:
        for part in split(g):
            mean = math.degrees(math.atan2(sum(math.sin(math.radians(lch[i, 2])) for i in part),
                                           sum(math.cos(math.radians(lch[i, 2])) for i in part))) % 360.0
            name = f"hue_{int(round(mean)) % 360:03d}"
            while name in out:
                name += "b"
            out[name] = [cols[i] for i in sorted(part, key=lambda i: lch[i, 0])]
    return out


def palette_ramps(palette) -> dict[str, list[RGB]]:
    """Every ramp of a palette: its `#ramp` declarations, else the ramps :func:`derive_ramps` finds.

    ``None`` returns Mode 8's default material ramps.
    """
    if palette is None:
        return {k: list(v["default"]) for k, v in MATERIALS.items()}
    declared = declared_ramps(palette)
    if declared:
        return declared
    return derive_ramps(_colors_of(palette))


def _resample(cols: list[RGB], n: int) -> list[RGB]:
    m = len(cols)
    if n == m:
        return list(cols)
    if m == 1:
        return [cols[0]] * n
    if n == 1:
        return [cols[(m - 1) // 2 + (1 if m % 2 == 0 else 0)]]
    if n < m:
        # Keep the ends, spread the rest evenly (a 5-tone ramp asked for 3 gives dark, mid, light).
        return [cols[round(i * (m - 1) / (n - 1))] for i in range(n)]
    # Too few colors: keep the middle of the request on the middle of the ramp (biased up) and repeat
    # the ends, so a 4-tone ramp asked for 5 gives dark, d1, mid, light, light: base, shadow and light
    # stay distinct for the procedural art that leans on the middle tones.
    off = m // 2 - n // 2
    return [cols[min(m - 1, max(0, i + off))] for i in range(n)]


def _material_affinity(lch: np.ndarray, material: str) -> np.ndarray:
    """How far each color (OKLCh rows) is from `material`'s family; 0 = on the reference ramp.

    Chromatic materials compare hue with the reference ramp's hue *at the same lightness* (so a
    cool shadow or a warm light of the same family still matches) and penalise colors much greyer
    than the material. Low-chroma materials (stone, metal, ...) favour greys and only mildly care
    about hue.
    """
    ref = oklch(np.array(MATERIALS[material]["default"], dtype=float))
    ref_c = float(np.median(ref[:, 1]))
    if ref_c < 0.045:
        tint = np.where(lch[:, 1] > 0.03, np.abs([hue_delta(float(ref[len(ref) // 2, 2]), float(h))
                                                  for h in lch[:, 2]]) / 120.0, 0.0)
        return np.maximum(0.0, lch[:, 1] - 0.025) / 0.03 + tint
    # Unwrap the reference hues so they can be interpolated by lightness.
    hs = [float(ref[0, 2])]
    for h in ref[1:, 2]:
        hs.append(hs[-1] + hue_delta(hs[-1], float(h)))
    href = np.interp(lch[:, 0], ref[:, 0], np.array(hs))
    dh = np.abs([hue_delta(float(a) % 360.0, float(b)) for a, b in zip(href, lch[:, 2])])
    grey = np.maximum(0.0, 0.55 * ref_c - lch[:, 1]) / (0.55 * ref_c)
    return dh / 25.0 + 3.0 * grey


def _auto_ramp(cols: list[RGB], material: str, n: int) -> list[RGB]:
    """Pick `n` palette colors for `material`: its hue family, spread over lightness."""
    ref = oklch(np.array(MATERIALS[material]["default"], dtype=float))
    lch = oklch(np.array(cols, dtype=float))
    aff = _material_affinity(lch, material)
    want = min(n, 3, len(cols))
    cand: list[int] = []
    for thr in (0.8, 1.2, 1.8, 2.6, 4.0, 7.0, float("inf")):
        cand = [i for i in range(len(cols)) if aff[i] <= thr]
        distinct = len({round(float(lch[i, 0]), 2) for i in cand})
        # Enough tones, or two tones of the right family: repeating them beats borrowing another hue.
        if distinct >= want or (thr >= 1.8 and distinct >= 2):
            break
    cand.sort(key=lambda i: lch[i, 0])
    if len(cand) <= n:
        return _resample([cols[i] for i in cand], n)
    # Targets: the default ramp's lightness resampled to n tones.
    tL = np.interp(np.linspace(0, len(ref) - 1, n), np.arange(len(ref)), ref[:, 0])
    m = len(cand)
    Ls = np.array([lch[i, 0] for i in cand])
    cost_c = np.array([aff[i] for i in cand]) * 0.08
    INF = float("inf")
    dp = np.full((n, m), INF)
    prev = np.zeros((n, m), dtype=int)
    for j in range(m):
        dp[0, j] = abs(Ls[j] - tL[0]) + cost_c[j]
    for k in range(1, n):
        for j in range(k, m):
            best, arg = INF, -1
            for p in range(k - 1, j):
                step = Ls[j] - Ls[p]
                pen = 0.0 if step >= 0.05 else (0.05 - step) * 6.0
                v = dp[k - 1, p] + pen
                if v < best:
                    best, arg = v, p
            dp[k, j] = best + abs(Ls[j] - tL[k]) + cost_c[j]
            prev[k, j] = arg
    j = int(np.argmin(dp[n - 1]))
    picked = [j]
    for k in range(n - 1, 0, -1):
        j = int(prev[k, j])
        picked.append(j)
    return [cols[cand[j]] for j in reversed(picked)]


def ramp(palette, material: str, n: int | None = None) -> list[RGB]:
    """A dark -> light ramp of `n` colors for `material` on `palette`.

    `palette` takes the same forms as :func:`mode8.pixelize.palette_colors` (``None``, a bundled name,
    a file path, a color list). ``None`` returns Mode 8's default ramp for the material. Otherwise the
    palette's ``#ramp`` declaration for the material (or one of its aliases) is used, else colors are
    derived from the palette by chromaticity. `n` defaults to the ramp's own length; longer requests
    repeat colors only when the palette has too few. Never returns ``#000000``.
    """
    canon = canonical_material(material)
    if canon is None:
        raise InputError(f"unknown material '{material}'; choose from {', '.join(MATERIALS)}", param="material")
    if n is not None and n < 1:
        raise InputError("a ramp needs at least 1 color", param="n")
    if palette is None:
        base = list(MATERIALS[canon]["default"])
        return _resample(base, n or len(base))
    declared = declared_ramps(palette)
    hit = None
    for name, cols in declared.items():
        if canonical_material(name) == canon and name == canon:
            hit = cols
            break
    if hit is None:
        for name, cols in declared.items():
            if canonical_material(name) == canon:
                hit = cols
                break
    if hit is None and "*" in declared:
        hit = declared["*"]
    if hit is not None:
        hit = [c for c in hit if c != BLACK] or hit
        return _resample(hit, n or len(hit))
    cols = _colors_of(palette)
    if not cols:
        raise InputError("palette has no non-black colors to draw with", param="palette")
    k = n or len(MATERIALS[canon]["default"])
    return _auto_ramp(cols, canon, min(k, len(cols)) if n is None else k)


COOL_POLE = 285.0  # OKLCh hue of blue-violet: shadows lean toward it, lights away from it (P6)
CHROMATIC = 0.03     # OKLCh chroma below which a tone's hue is too unstable to grade


def ramp_stats(cols) -> dict:
    """Lightness steps and hue travel of a ramp (P5 / P6 measurements).

    Returns ``{"L", "steps", "hue_spread", "hue_travel", "warm_lights"}``. Hue figures only use the
    clearly chromatic tones (OKLCh chroma >= 0.03): `hue_spread` is the widest hue difference among
    them, `hue_travel` the absolute hue change from the darkest to the lightest of them, and
    `warm_lights` is True when the lightest sits farther from the blue-violet cool pole (285 degrees)
    than the darkest, i.e. shadows are cooler and lights warmer.
    """
    lch = oklch(np.array(cols, dtype=float))
    L = [round(float(v), 4) for v in lch[:, 0]]
    steps = [round(L[i + 1] - L[i], 4) for i in range(len(L) - 1)]
    chrom = [i for i in range(len(cols)) if lch[i, 1] >= CHROMATIC]
    spread = travel = 0.0
    warm = False
    if len(chrom) >= 2:
        hs = [float(lch[i, 2]) for i in chrom]
        rel = [hue_delta(hs[0], h) for h in hs]
        spread = max(rel) - min(rel)
        travel = abs(rel[-1])
        warm = abs(hue_delta(hs[-1], COOL_POLE)) > abs(hue_delta(hs[0], COOL_POLE))
    return {"L": L, "steps": steps, "hue_spread": round(spread, 2), "hue_travel": round(travel, 2),
            "warm_lights": bool(warm)}


__all__ = [
    "MATERIALS",
    "canonical_material",
    "declared_ramps",
    "derive_ramps",
    "palette_ramps",
    "ramp",
    "ramp_stats",
    "oklab",
    "oklch",
]
