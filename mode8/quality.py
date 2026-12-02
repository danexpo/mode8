"""mode8.quality: Pixel-art quality measurements.

:func:`check_quality` runs the advisory craft rules below (warnings plus an experimental 0..10 score). The
measurement functions after them (fidelity, duplicate lines, checkerboards, orphans, key residue, frames,
double outlines, margins, ground shadows, color budget, tile wrap) are what :mod:`mode8.lint` gates on when it
is given an ``art_type`` (the quality bar of the round 1 plan, section 1).

  * ``orphan_pixels`` - opaque non-black pixels with no 8-connected neighbour of the exact same
    color (single-pixel noise). The ``#000000`` outer outline is ignored. It warns when they are more than
    `max_orphan_ratio` (10%, the gate's sprite limit) of the non-black pixels, or when the noise specks (an
    isolated pixel whose 8 neighbours are one other color, or that floats in transparency) are more than 0.5%
    (`flat_orphan_ratio`): the limits the measured gate uses (round 2), so a highlight or an eye glint of refined
    art is not noise.
  * ``jaggies`` - kinks in the four outer silhouette profiles (top / bottom / left / right). Each
    profile is run-length encoded into staircase runs; a run that is a local spike or dip of at
    least 2 px against both neighbours while all three step the same +-1 direction (e.g. ``3, 1, 3``
    or ``1, 4, 1``) is a kink. Clean lines (``2, 2, 2``), 1:1 diagonals and smooth curves whose
    run lengths change monotonically (``4, 2, 1, 1, 2, 4``) produce no kinks.
  * ``ramp_harmony`` - groups the colors the sprite uses into ramps (by the palette's declared
    ``#ramp``s when it has them, else with :func:`mode8.recolor.ramp_groups`) and checks OKLab
    lightness steps of the ungrouped ones, near-duplicate colors and rarely used colors. A palette's
    unused colors are never graded.
"""
from __future__ import annotations

import os

import numpy as np
from PIL import Image

from .errors import InputError
from .pixelize import load_palette, palette_colors, resolve_palette, srgb_to_oklab
from .recolor import ramp_groups

QUALITY_RULES = ("orphan_pixels", "jaggies", "ramp_harmony")

MAX_PIXELS_LISTED = 64
RAMP_MIN_STEP = 0.04  # OKLab L: adjacent ramp colors closer than this read as muddy
RAMP_MAX_STEP = 0.30  # OKLab L: adjacent ramp colors farther than this are missing a midtone
NEAR_DUPLICATE_DIST = 0.02  # OKLab euclidean distance under which two colors are near-duplicates
RARE_COLOR_PIXELS = 3  # a color used by fewer pixels than this is "rare"
RARE_MIN_OPAQUE = 64  # rare colors are only counted on images with at least this many opaque px

_NEIGHBOURS = ((-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1))


def _hex(c) -> str:
    return "#%02x%02x%02x" % tuple(int(v) for v in c[:3])


def _xy_list(points, cap: int = MAX_PIXELS_LISTED) -> list[list[int]]:
    return [[int(x), int(y)] for x, y in points[:cap]]


# --------------------------------------------------------------------------- orphan pixels


def _orphans(arr: np.ndarray, opaque: np.ndarray) -> tuple[list[tuple[int, int]], int]:
    """Return (orphan (x, y) list in row-major order, non-black opaque pixel count)."""
    h, w = opaque.shape
    if h == 0 or w == 0:
        return [], 0
    rgb = arr[..., :3].astype(np.int64)
    key = (rgb[..., 0] << 16) | (rgb[..., 1] << 8) | rgb[..., 2]
    key = np.where(opaque, key, -1)
    candidates = opaque & (key != 0)
    padded = np.pad(key, 1, constant_values=-1)
    same = np.zeros_like(candidates)
    for dx, dy in _NEIGHBOURS:
        same |= padded[1 + dy : 1 + dy + h, 1 + dx : 1 + dx + w] == key
    orphan = candidates & ~same
    pts = [(int(x), int(y)) for y, x in np.argwhere(orphan)]
    return pts, int(candidates.sum())


# --------------------------------------------------------------------------- jaggies


def _profiles(opaque: np.ndarray) -> list[tuple[str, list[list[tuple[int, int]]]]]:
    """The 4 outer silhouette profiles as contiguous segments of (position, value) samples.

    Horizontal profiles (top / bottom) sample one value (y) per column x; vertical profiles
    (left / right) sample one value (x) per row y. Empty columns / rows split a profile.
    """
    h, w = opaque.shape
    out: list[tuple[str, list[list[tuple[int, int]]]]] = []
    if h == 0 or w == 0:
        return out
    col_any = opaque.any(axis=0)
    row_any = opaque.any(axis=1)
    top = np.argmax(opaque, axis=0)
    bottom = h - 1 - np.argmax(opaque[::-1, :], axis=0)
    left = np.argmax(opaque, axis=1)
    right = w - 1 - np.argmax(opaque[:, ::-1], axis=1)
    for name, present, vals in (("top", col_any, top), ("bottom", col_any, bottom),
                                ("left", row_any, left), ("right", row_any, right)):
        segs: list[list[tuple[int, int]]] = []
        cur: list[tuple[int, int]] = []
        for pos, ok in enumerate(present):
            if ok:
                cur.append((pos, int(vals[pos])))
            elif cur:
                segs.append(cur)
                cur = []
        if cur:
            segs.append(cur)
        out.append((name, segs))
    return out


def _runs(seg: list[tuple[int, int]]) -> list[tuple[int, int, int]]:
    """Run-length encode a profile segment into (value, start_pos, length) runs."""
    runs: list[tuple[int, int, int]] = []
    for pos, val in seg:
        if runs and runs[-1][0] == val:
            v, s, n = runs[-1]
            runs[-1] = (v, s, n + 1)
        else:
            runs.append((val, pos, 1))
    return runs


def staircase_kinks(run_lengths, steps) -> list[int]:
    """Indices of kink runs given run lengths ``r`` and the value step between consecutive runs.

    ``steps[i]`` is ``value[i + 1] - value[i]``. Run ``i`` (never the first / last, which are
    truncated by the silhouette) is a kink when both its incoming and outgoing steps are the same
    +-1 direction and it is a spike or dip of at least 2 px against both neighbours.
    """
    r = [int(v) for v in run_lengths]
    st = [int(v) for v in steps]
    kinks: list[int] = []
    for i in range(1, len(r) - 1):
        d1, d2 = st[i - 1], st[i]
        if d1 != d2 or abs(d1) != 1:
            continue
        dip = r[i] <= r[i - 1] - 2 and r[i] <= r[i + 1] - 2
        spike = r[i] >= r[i - 1] + 2 and r[i] >= r[i + 1] + 2
        if dip or spike:
            kinks.append(i)
    return kinks


def _jaggies(opaque: np.ndarray) -> list[list[tuple[int, int]]]:
    """Return each detected kink as the list of its (x, y) silhouette pixels (deduplicated)."""
    found: dict[tuple[tuple[int, int], ...], None] = {}
    for name, segs in _profiles(opaque):
        horizontal = name in ("top", "bottom")
        for seg in segs:
            runs = _runs(seg)
            if len(runs) < 3:
                continue
            lengths = [n for _, _, n in runs]
            steps = [runs[k + 1][0] - runs[k][0] for k in range(len(runs) - 1)]
            for i in staircase_kinks(lengths, steps):
                v, s, n = runs[i]
                pts = tuple((p, v) if horizontal else (v, p) for p in range(s, s + n))
                found.setdefault(pts, None)
    return sorted((list(k) for k in found), key=lambda pts: (pts[0][1], pts[0][0]))


# --------------------------------------------------------------------------- ramp harmony


def _palette_colors(palette) -> list[tuple[int, int, int]]:
    return [tuple(int(v) for v in row) for row in palette_colors(palette)]


def _declared_groups(palette) -> list[list[tuple[int, int, int]]]:
    """The palette's declared `#ramp`s (dark -> light), widest first; the `*` wildcard ramp is not a
    material and is left out. A palette without declarations (or a color list) has none."""
    from .ramps import declared_ramps

    try:
        decl = declared_ramps(palette)
    except (InputError, OSError):
        return []
    rows = [[tuple(int(v) for v in c) for c in cols] for name, cols in decl.items() if name != "*"]
    return sorted(rows, key=len, reverse=True)


def _ramp_harmony(arr: np.ndarray, opaque: np.ndarray, palette) -> dict:
    rgb = arr[..., :3][opaque].reshape(-1, 3)
    counts: dict[tuple[int, int, int], int] = {}
    if len(rgb):
        uniq, cnt = np.unique(rgb, axis=0, return_counts=True)
        counts = {tuple(int(v) for v in u): int(c) for u, c in zip(uniq, cnt)}
    # Only the colors the sprite actually draws are graded, grouped into ramps among themselves: a
    # palette's unused entries (or its midtones a sprite deliberately skips) are not the sprite's fault.
    # `palette` is still resolved, so an unknown palette is reported as before.
    curated: list[list[tuple[int, int, int]]] = []
    if palette is not None:
        _palette_colors(palette)
        curated = _declared_groups(palette)
    cols = sorted(c for c in counts if c != (0, 0, 0))
    # A palette's declared `#ramp`s (mode8/palettes, BC12) are curated ramps: the colors a sprite draws from
    # one belong together and their spacing is the palette's design, so they are grouped by those ramps
    # and not step-graded (a blue cloth next to a steel grey is two materials, not one muddy ramp). Colors
    # outside every declared ramp are grouped by hue among themselves and graded as before.
    in_curated = set()
    groups_used = []
    for ramp in curated:
        used = [c for c in ramp if c in counts and c not in in_curated]
        if used:
            groups_used.append(used)
            in_curated.update(used)
    rest = [c for c in cols if c not in in_curated]
    ramps = groups_used + (ramp_groups(rest) if rest else [])
    steps: list[dict] = []
    for ramp in ramps[len(groups_used):]:
        if len(ramp) < 2:
            continue
        L = srgb_to_oklab(np.array(ramp, dtype=float))[:, 0]
        for k in range(len(ramp) - 1):
            dl = float(L[k + 1] - L[k])
            if dl < RAMP_MIN_STEP or dl > RAMP_MAX_STEP:
                steps.append({"from": _hex(ramp[k]), "to": _hex(ramp[k + 1]), "dL": round(dl, 4),
                              "kind": "muddy" if dl < RAMP_MIN_STEP else "gap"})

    pairs: list[tuple[tuple[int, int, int], tuple[int, int, int], float]] = []
    if len(cols) >= 2:
        lab = srgb_to_oklab(np.array(cols, dtype=float))
        d = np.sqrt(((lab[:, None, :] - lab[None, :, :]) ** 2).sum(axis=-1))
        ii, jj = np.nonzero(np.triu(d < NEAR_DUPLICATE_DIST, k=1))
        pairs = [(cols[i], cols[j], float(d[i, j])) for i, j in zip(ii, jj)]

    total_opaque = int(opaque.sum())
    rare = 0
    if total_opaque >= RARE_MIN_OPAQUE:
        rare = sum(1 for c in cols if 0 < counts.get(c, 0) < RARE_COLOR_PIXELS)

    # Pixels to point at: where the less-used member of each near-duplicate pair is drawn.
    pts: list[tuple[int, int]] = []
    if pairs:
        stray = {min((a, b), key=lambda c: (counts.get(c, 0), c)) for a, b, _ in pairs}
        keys = np.array([(c[0] << 16) | (c[1] << 8) | c[2] for c in stray], dtype=np.int64)
        full = arr[..., :3].astype(np.int64)
        key = (full[..., 0] << 16) | (full[..., 1] << 8) | full[..., 2]
        hit = opaque & np.isin(key, keys)
        pts = [(int(x), int(y)) for y, x in np.argwhere(hit)[:MAX_PIXELS_LISTED]]

    return {
        "ramp_count": len(ramps),
        "ramp_issues": len(steps),
        "near_duplicate_pairs": len(pairs),
        "rare_colors": rare,
        "steps": steps,
        "pairs": [[_hex(a), _hex(b), round(dd, 4)] for a, b, dd in pairs],
        "pixels": pts,
    }


# --------------------------------------------------------------------------- entry points


def check_quality(
    im: Image.Image,
    palette: np.ndarray | str | None = None,
    rules: list[str] | tuple[str, ...] | None = None,
    max_orphan_ratio: float = 0.10,
    max_jaggy_kinks: int | None = None,
    max_flat_orphan_ratio: float = 0.005,
) -> dict:
    """Run the advisory quality rules on `im` and return ``{pass, score, issues, metrics, ...}``.

    `palette` (path / bundled name / (N, 3) array) is validated, but ``ramp_harmony`` grades only
    the colors present in `im` (grading the whole palette gave every sprite the same warnings).
    `max_jaggy_kinks` defaults to
    ``max(1, (w + h) // 32)``. The score (0..10) is experimental and advisory only.
    """
    if rules is None:
        active = list(QUALITY_RULES)
    else:
        if isinstance(rules, str):
            rules = [rules]
        bad = [r for r in rules if r not in QUALITY_RULES]
        if bad:
            raise InputError(f"unknown quality rule(s) {bad}; choose from {', '.join(QUALITY_RULES)}", param="quality_rules")
        active = [r for r in QUALITY_RULES if r in rules]
    max_orphan_ratio = float(max_orphan_ratio)
    if not max_orphan_ratio >= 0.0:
        raise InputError(f"max_orphan_ratio must be >= 0, got {max_orphan_ratio}", param="max_orphan_ratio")
    if max_jaggy_kinks is not None and int(max_jaggy_kinks) < 0:
        raise InputError(f"max_jaggy_kinks must be >= 0, got {max_jaggy_kinks}", param="max_jaggy_kinks")

    arr = np.asarray(im.convert("RGBA"))
    if arr.ndim != 3:  # 0-sized images can come back without the channel axis
        arr = np.zeros((im.height, im.width, 4), dtype=np.uint8)
    h, w = arr.shape[:2]
    opaque = arr[..., 3] >= 128

    issues: list[dict] = []
    metrics = {
        "orphan_pixels": 0,
        "orphan_ratio": 0.0,
        "flat_orphan_ratio": 0.0,
        "jaggy_kinks": 0,
        "ramp_count": 0,
        "ramp_issues": 0,
        "near_duplicate_pairs": 0,
        "rare_colors": 0,
    }
    score = 10.0
    default_kinks = max(1, (w + h) // 32)

    if "orphan_pixels" in active:
        pts, nonblack = _orphans(arr, opaque)
        ratio = len(pts) / max(1, nonblack)
        st = orphan_stats(im) if pts else {"flat": 0, "detached": 0}
        flat = st["flat"] + st["detached"]  # noise: a speck in a flat region, or floating in transparency
        flat_ratio = flat / max(1, nonblack)
        metrics["orphan_pixels"] = len(pts)
        metrics["orphan_ratio"] = round(ratio, 4)
        metrics["flat_orphan_ratio"] = round(flat_ratio, 4)
        if pts and (ratio > max_orphan_ratio or flat_ratio > max_flat_orphan_ratio):
            where = (f"{flat} inside flat regions or floating ({flat_ratio:.1%})" if flat_ratio > max_flat_orphan_ratio
                     else f"{ratio:.1%} of non-black pixels")
            issues.append({
                "rule": "orphan_pixels",
                "severity": "warn",
                "msg": f"{len(pts)} orphan pixel(s) have no same-color neighbour ({where})",
                "count": len(pts),
                "pixels": _xy_list(pts),
            })
        score -= min(3.0, 3.0 * ratio / 0.05)

    if "jaggies" in active:
        kinks = _jaggies(opaque)
        eff = default_kinks if max_jaggy_kinks is None else int(max_jaggy_kinks)
        metrics["jaggy_kinks"] = len(kinks)
        if len(kinks) > eff:
            flat = [p for k in kinks for p in k]
            issues.append({
                "rule": "jaggies",
                "severity": "warn",
                "msg": f"{len(kinks)} silhouette kink(s) break otherwise regular staircases (allowed {eff})",
                "count": len(kinks),
                "pixels": _xy_list(flat),
            })
        score -= min(3.0, 3.0 * len(kinks) / (4 * default_kinks))

    if "ramp_harmony" in active:
        rh = _ramp_harmony(arr, opaque, palette)
        for k in ("ramp_count", "ramp_issues", "near_duplicate_pairs", "rare_colors"):
            metrics[k] = rh[k]
        if rh["near_duplicate_pairs"] or rh["ramp_issues"]:
            parts = []
            if rh["near_duplicate_pairs"]:
                parts.append(f"{rh['near_duplicate_pairs']} near-duplicate color pair(s)")
            if rh["ramp_issues"]:
                parts.append(f"{rh['ramp_issues']} uneven ramp step(s)")
            issues.append({
                "rule": "ramp_harmony",
                "severity": "warn",
                "msg": "palette ramps: " + ", ".join(parts),
                "count": rh["near_duplicate_pairs"] + rh["ramp_issues"],
                "pixels": _xy_list(rh["pixels"]),
                "pairs": rh["pairs"],
                "steps": rh["steps"],
            })
        score -= min(2.0, 1.0 * rh["near_duplicate_pairs"])
        score -= min(1.5, 0.5 * rh["ramp_issues"])
        score -= min(0.5, 0.1 * rh["rare_colors"])

    score = max(0.0, min(10.0, score))
    return {
        "pass": len(issues) == 0,
        "score": round(score, 3),
        "score_experimental": True,
        "rules": active,
        "size": [w, h],
        "issues": issues,
        "metrics": metrics,
    }


def check_quality_file(path: str, palette=None, **kw) -> dict:
    """:func:`check_quality` on an image file; adds the ``path`` to the result."""
    with Image.open(path) as im:
        im.load()
        res = check_quality(im, palette=palette, **kw)
    res["path"] = str(path)
    return res


# --------------------------------------------------------------------------- fidelity (P11)

FIDELITY_BG = (128, 128, 128)


def _composite_l(im: Image.Image, bg=FIDELITY_BG) -> tuple[np.ndarray, np.ndarray]:
    """OKLab lightness of `im` composited over a neutral grey, plus its alpha (0..1)."""
    a = np.asarray(im.convert("RGBA")).astype(float)
    al = a[..., 3:4] / 255.0
    rgb = a[..., :3] * al + np.array(bg, dtype=float) * (1.0 - al)
    return srgb_to_oklab(rgb)[..., 0], al[..., 0]


def _blur(x: np.ndarray, sigma: float = 1.5) -> np.ndarray:
    r = max(1, int(round(3 * sigma)))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    p = np.pad(x, r, mode="reflect")
    y = np.apply_along_axis(lambda v: np.convolve(v, k, mode="valid"), 0, p)
    return np.apply_along_axis(lambda v: np.convolve(v, k, mode="valid"), 1, y)


def ssim_map(a: np.ndarray, b: np.ndarray, sigma: float = 1.5) -> np.ndarray:
    """Structural similarity map of two lightness images in 0..1 (Gaussian window)."""
    c1, c2 = 0.01 ** 2, 0.03 ** 2
    ma, mb = _blur(a, sigma), _blur(b, sigma)
    va = _blur(a * a, sigma) - ma * ma
    vb = _blur(b * b, sigma) - mb * mb
    cov = _blur(a * b, sigma) - ma * mb
    return ((2 * ma * mb + c1) * (2 * cov + c2)) / ((ma * ma + mb * mb + c1) * (va + vb + c2))


def fidelity(out: Image.Image, reference: Image.Image) -> float:
    """P11: how much the output still looks like the render it came from (mean SSIM, -1..1).

    `reference` is the render's mapped area, area-downscaled to the output's size and position
    (:func:`mode8.pixelize.pixelize_render` with ``return_reference=True``). Both are composited over
    neutral grey and compared on OKLab lightness inside the bounding box of their union."""
    if out.size != reference.size:
        reference = reference.resize(out.size, Image.BOX)
    la, aa = _composite_l(out)
    lb, ab = _composite_l(reference)
    m = (aa > 0.5) | (ab > 0.5)
    if not m.any():
        return 0.0
    ys, xs = np.nonzero(m)
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    pad = 2
    y0, x0 = max(0, y0 - pad), max(0, x0 - pad)
    y1, x1 = min(m.shape[0], y1 + pad), min(m.shape[1], x1 + pad)
    s = ssim_map(la[y0:y1, x0:x1], lb[y0:y1, x0:x1])
    return round(float(s.mean()), 4)


def _local_contrast(L: np.ndarray) -> np.ndarray:
    """3x3 max minus min of a lightness map (edge contrast that tolerates a 1 px shift)."""
    h, w = L.shape
    p = np.pad(L, 1, mode="edge")
    st = np.stack([p[1 + dy:1 + dy + h, 1 + dx:1 + dx + w] for dy in (-1, 0, 1) for dx in (-1, 0, 1)])
    return st.max(axis=0) - st.min(axis=0)


def _interior(mask: np.ndarray) -> np.ndarray:
    h, w = mask.shape
    p = np.pad(mask, 1, constant_values=False)
    st = np.stack([p[1 + dy:1 + dy + h, 1 + dx:1 + dx + w] for dy in (-1, 0, 1) for dx in (-1, 0, 1)])
    return st.all(axis=0)


def sharpness(out: Image.Image, reference: Image.Image, min_edge: float = 0.05) -> float | None:
    """T1-3: how much of the render's edge contrast the output kept (0..1; 1 = every edge at least as crisp).

    `reference` is the render's area-downscaled image aligned with `out` (as for :func:`fidelity`). Inside the
    subject (3x3 windows opaque in both), wherever the reference has an edge (local OKLab L contrast at least
    `min_edge`), the output's local contrast is compared with it: ``sum(min(out, ref)) / sum(ref)``. Averaging
    away a visor slit, a highlight or a shield rim lowers it; noise does not raise it (that is `orphan_ratio`'s
    job). None when the reference has too few edges to judge."""
    if out.size != reference.size:
        reference = reference.resize(out.size, Image.BOX)
    la, aa = _composite_l(out)
    lb, ab = _composite_l(reference)
    ca, cb = _local_contrast(la), _local_contrast(lb)
    sel = _interior(aa > 0.5) & _interior(ab > 0.5) & (cb >= min_edge)
    if sel.sum() < 8:
        return None
    return round(float(np.minimum(ca, cb)[sel].sum() / max(1e-9, cb[sel].sum())), 4)


VALUE_STEP = 0.035  # OKLab L: two levels closer than this read as one value
VALUE_MAJOR = 0.2  # a color group this large a share of the subject is a "major cluster" (P5)
VALUE_DARK_L = 0.22  # near-black: what crushed shading collapses into
VALUE_DARK_SHARE = 0.35  # P5: at most this share of the subject may be near-black (unless the render is)
VALUE_DARK_SHARE_STANDALONE = 0.55  # without a render reference, 35%..55% dark clothing warns; >55% is crushed black


def value_structure(im: Image.Image, reference: Image.Image | None = None) -> dict:
    """T1-3 / P5: value steps per major color group and the near-black share of the subject.

    The subject's interior (opaque pixels not on the silhouette edge) is grouped into hue families
    (:func:`mode8.recolor.ramp_groups`); every group covering at least :data:`VALUE_MAJOR` of it should show at
    least 3 lightness levels :data:`VALUE_STEP` apart (each used by 2% of the group or more), or it reads as a
    flat cut-out. ``dark_share`` is the share of the interior at OKLab L <= :data:`VALUE_DARK_L` (armor crushed
    to black); ``ref_dark_share`` is the same on the reference render, so a subject that really is black is
    not penalized. Ink families (lightest color at L <= 0.3: outlines and inner lines) are not graded for steps.
    Returns ``{"groups": [{"colors", "share", "steps", "ink"}], "flat_groups", "dark_share",
    "ref_dark_share", "interior"}``."""
    a = np.asarray(im.convert("RGBA"))
    op = a[..., 3] >= 128
    if op.all() and min(op.shape) >= 8:
        # an opaque picture on a flat backdrop (a portrait with bg="fill"): the backdrop is not the subject
        k = (a[..., 0].astype(np.int64) << 16) | (a[..., 1].astype(np.int64) << 8) | a[..., 2]
        vals, cnt = np.unique(k, return_counts=True)
        top = vals[cnt.argmax()]
        border = np.concatenate([k[0], k[-1], k[:, 0], k[:, -1]])
        if cnt.max() >= 0.2 * k.size and (border == top).mean() >= 0.5:
            op = op & (k != top)
    p = np.pad(~op, 1, constant_values=True)
    edge = op & (p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:])
    inner = op & ~edge
    n = int(inner.sum())
    out = {"groups": [], "flat_groups": 0, "dark_share": 0.0, "ref_dark_share": None, "interior": n}
    if n < 40:
        return out
    rgb = a[..., :3][inner].reshape(-1, 3)
    L = _lab(rgb)[:, 0]
    out["dark_share"] = round(float((L <= VALUE_DARK_L).mean()), 4)
    cols, inv, cnt = np.unique(rgb, axis=0, return_inverse=True, return_counts=True)
    inv = np.asarray(inv).reshape(-1)
    count = {tuple(int(v) for v in c): int(k) for c, k in zip(cols, cnt)}
    chrom = [c for c in count if c != (0, 0, 0)]
    groups = ramp_groups(chrom) if chrom else []
    if len(groups) >= 2:
        from .recolor import NEUTRAL_CHROMA

        labs = {c: _lab(np.array(c)) for c in chrom}
        ch = {c: float(np.hypot(labs[c][1], labs[c][2])) for c in chrom}
        hue = {c: float(np.degrees(np.arctan2(labs[c][2], labs[c][1])) % 360.0) for c in chrom}
        # A slightly tinted highlight / shadow (e.g. cool silver above steel) can straddle NEUTRAL_CHROMA and
        # land in the neutral group; also count it toward a chromatic group of its hue when it extends that
        # group's lightness range (without stripping it from the neutral group).
        if all(ch[c] < NEUTRAL_CHROMA for c in groups[0]):
            neutral = list(groups[0])
            chrom_groups = [list(g) for g in groups[1:]]
            kept_neutral = []
            for c in neutral:
                if ch[c] < 0.015:
                    kept_neutral.append(c)
                    continue
                lc, hc = float(labs[c][0]), hue[c]
                best_i, best_dh = None, 31.0
                for idx, cg in enumerate(chrom_groups):
                    ls = [float(labs[x][0]) for x in cg]
                    if min(ls) <= lc <= max(ls):
                        continue
                    angs = [np.radians(hue[x]) for x in cg]
                    mh = float(np.degrees(np.arctan2(sum(np.sin(angs)), sum(np.cos(angs)))) % 360.0)
                    dh = abs((hc - mh + 180.0) % 360.0 - 180.0)
                    if dh <= 30.0 and dh < best_dh:
                        best_i, best_dh = idx, dh
                if best_i is not None:
                    chrom_groups[best_i].append(c)
                else:
                    kept_neutral.append(c)
            if not kept_neutral:
                groups = chrom_groups
            else:
                # Only drop attached colors from neutral if the remaining neutral group stays valid or minor
                rem_share = sum(count[c] for c in kept_neutral) / n
                if rem_share < VALUE_MAJOR:
                    groups = [kept_neutral] + chrom_groups
                else:
                    rem_tot = sum(count[c] for c in kept_neutral)
                    rem_gl = sorted(((float(labs[c][0]), count[c]) for c in kept_neutral))
                    rem_lv: list[float] = []
                    for lv, k in rem_gl:
                        if k >= max(2, 0.02 * rem_tot) and (not rem_lv or lv - rem_lv[-1] >= VALUE_STEP):
                            rem_lv.append(lv)
                    groups = ([kept_neutral] if len(rem_lv) >= 3 else [neutral]) + chrom_groups
    for g in groups:
        share = sum(count[c] for c in g) / n
        if share < VALUE_MAJOR:
            continue
        tot = sum(count[c] for c in g)
        gl = sorted(((float(_lab(np.array(c))[0]), count[c]) for c in g))
        levels: list[float] = []
        for lv, k in gl:
            if k < max(2, 0.02 * tot):
                continue
            if not levels or lv - levels[-1] >= VALUE_STEP:
                levels.append(lv)
        ink = bool(gl[-1][0] <= 0.3)  # an outline / inner-line color family is not a material
        # A glossy specular highlight (bright neutral touching this group in the interior) counts as its top step.
        if len(levels) == 2 and not ink and gl[-1][0] < 0.88:
            g_set = set(g)
            spec_cs = [c for c in count if c not in g_set and c != (0, 0, 0)
                       and float(_lab(np.array(c))[0]) >= 0.90
                       and float(np.hypot(_lab(np.array(c))[1], _lab(np.array(c))[2])) < 0.035]
            if spec_cs and sum(count[c] for c in spec_cs) >= 4:
                g_mask = np.zeros(inner.shape, dtype=bool)
                s_mask = np.zeros(inner.shape, dtype=bool)
                rgb_img = a[..., :3]
                for c in g_set:
                    g_mask |= inner & (rgb_img[..., 0] == c[0]) & (rgb_img[..., 1] == c[1]) & (rgb_img[..., 2] == c[2])
                for c in spec_cs:
                    s_mask |= inner & (rgb_img[..., 0] == c[0]) & (rgb_img[..., 1] == c[1]) & (rgb_img[..., 2] == c[2])
                gp = np.pad(g_mask, 1, constant_values=False)
                touch = s_mask & (gp[:-2, 1:-1] | gp[2:, 1:-1] | gp[1:-1, :-2] | gp[1:-1, 2:])
                if touch.any():
                    levels.append(max(float(_lab(np.array(c))[0]) for c in spec_cs))
        out["groups"].append({"colors": len(g), "share": round(share, 3), "steps": len(levels), "ink": ink})
        if len(levels) < 3 and not ink:
            out["flat_groups"] += 1
    if reference is not None:
        r = np.asarray(reference.convert("RGBA"))
        if r.shape[:2] == a.shape[:2]:
            rin = inner & (r[..., 3] >= 128)
            if rin.sum() >= 20:
                rl = _lab(r[..., :3][rin].reshape(-1, 3))[:, 0]
                out["ref_dark_share"] = round(float((rl <= VALUE_DARK_L + 0.05).mean()), 4)
    return out


BG_SHAPE_BAND = 2  # px inside the silhouette edge that a backdrop shape would occupy
BG_SHAPE_EDGE = 0.5  # share of the (non-ink) edge band one flat color must hold
BG_SHAPE_AREA = 0.2  # ... while covering this share of the subject
BG_SHAPE_SECTORS = 16  # ... and lining the silhouette in this many directions round its center
BG_SHAPE_SURROUND = 0.8  # ... at least this share of them


def bg_shape(im: Image.Image) -> dict:
    """T1-3 / P9: a flat backdrop kept behind a transparent subject (a hexagon plate, a sticker backing).

    Such a shape is one exact color that lines the silhouette from inside and covers a large area: within
    :data:`BG_SHAPE_BAND` px of the edge (outline and ink colors at OKLab L <= 0.3 left out) one color holds at
    least :data:`BG_SHAPE_EDGE` of the band, and that color's largest 4-connected region covers at least
    :data:`BG_SHAPE_AREA` of the subject, all the way round it (:data:`BG_SHAPE_SURROUND` of 16 directions from
    the subject's center; a flat cape lines one side). Shaded subjects spread their edge over several colors.
    Returns ``{"found", "color", "edge_share", "area_share", "surround"}``."""
    a = np.asarray(im.convert("RGBA"))
    op = a[..., 3] >= 128
    res = {"found": False, "color": None, "edge_share": 0.0, "area_share": 0.0}
    n = int(op.sum())
    if n < 64:
        return res
    near = ~op
    band = np.zeros_like(op)
    for _ in range(BG_SHAPE_BAND + 1):
        p = np.pad(near, 1, constant_values=True)
        grown = near | p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]
        band |= grown & op
        near = grown
    L = _lab(a[..., :3])[..., 0]
    band &= L > 0.3
    if band.sum() < 16:
        return res
    k = (a[..., 0].astype(np.int64) << 16) | (a[..., 1].astype(np.int64) << 8) | a[..., 2]
    vals, cnt = np.unique(k[band], return_counts=True)
    j = int(cnt.argmax())
    c = int(vals[j])
    edge_share = float(cnt[j] / band.sum())
    from .pixelize import label_components

    lab, m = label_components(op & (k == c), 4)
    area = float(np.bincount(lab.ravel())[1:].max() / n) if m else 0.0
    # a plate surrounds the subject: its color lines the edge all the way round (a cape lines one side)
    ys, xs = np.nonzero(op)
    cy, cx = ys.mean(), xs.mean()
    by, bx = np.nonzero(band & (k == c))
    sectors = np.unique(((np.degrees(np.arctan2(by - cy, bx - cx)) % 360.0) // (360.0 / BG_SHAPE_SECTORS)).astype(int))
    res.update(color="#%06x" % c, edge_share=round(edge_share, 4), area_share=round(area, 4),
               surround=round(len(sectors) / BG_SHAPE_SECTORS, 3))
    # ... and a subject sits on it: a flat heart icon lines its own edge, but nothing else is drawn inside it;
    # and that subject is enclosed by the plate (a red-robed figure's face and staff reach its own edge)
    other = op & (k != c) & (L > 0.3)
    inside = float(other.sum() / n)
    res["inside_share"] = round(inside, 4)
    p2 = np.pad(~op, 1, constant_values=True)
    on_edge = other & (p2[:-2, 1:-1] | p2[2:, 1:-1] | p2[1:-1, :-2] | p2[1:-1, 2:])
    exposed = float(on_edge.sum() / max(1, other.sum()))
    res["subject_on_edge"] = round(exposed, 4)
    # a plate is a solid shape: the sprite fills most of its own box (a diagonal sword does not)
    fill_box = n / float((ys.max() - ys.min() + 1) * (xs.max() - xs.min() + 1))
    res["box_fill"] = round(fill_box, 4)
    res["found"] = bool(edge_share >= BG_SHAPE_EDGE and area >= BG_SHAPE_AREA
                        and len(sectors) >= BG_SHAPE_SURROUND * BG_SHAPE_SECTORS and inside >= 0.15
                        and fill_box >= 0.45 and exposed <= 0.05)
    return res


def flat_patch(im: Image.Image, top: float | None = None) -> float:
    """Share of the subject (or of its upper `top` part) covered by its largest single-color 4-connected patch.

    A big flat patch in the upper part of a character is a blank face or an unshaded cut-out; candidate ranking
    uses it to prefer the candidate that kept its eyes (T1-1)."""
    from .pixelize import label_components

    a = np.asarray(im.convert("RGBA"))
    op = a[..., 3] >= 128
    if not op.any():
        return 0.0
    if top is not None:
        ys = np.nonzero(op)[0]
        y0, y1 = int(ys.min()), int(ys.max())
        op = op.copy()
        op[int(y0 + (y1 - y0) * top) + 1:] = False
    n = int(op.sum())
    if n == 0:
        return 0.0
    k = (a[..., 0].astype(np.int64) << 16) | (a[..., 1].astype(np.int64) << 8) | a[..., 2]
    best = 0
    for c in np.unique(k[op]):
        lab, m = label_components(op & (k == c), 4)
        if m:
            best = max(best, int(np.bincount(lab.ravel())[1:].max()))
    return round(best / n, 4)


# --------------------------------------------------------------------------- measured gate rules (section 1.1)


def _lab(arr: np.ndarray) -> np.ndarray:
    return srgb_to_oklab(np.asarray(arr, dtype=float)[..., :3])


def duplicate_line_ratio(im: Image.Image) -> dict:
    """P1: share of detailed rows / columns that exactly repeat their neighbour.

    True 1x pixel art almost never repeats a detailed line; an image stretched by 1.6x repeats about 37% of
    them and a 2x upscale 50%, on both axes. ``ratio`` is the smaller axis: art repeats lines along one axis
    on its own (the straight walls of a flask), an upscale does on both. Lines with fewer than 3 color
    changes (flat sky, empty margins) are ignored.
    Returns ``{"ratio", "rows", "cols"}``."""
    a = np.asarray(im.convert("RGBA"))
    op = a[..., 3] >= 128
    key = (a[..., 0].astype(np.int64) << 24) | (a[..., 1].astype(np.int64) << 16) | (a[..., 2].astype(np.int64) << 8)
    key = np.where(op, key | 1, 0)

    def axis_ratio(k: np.ndarray) -> float:
        # lines are rows of k; compare row i with row i+1
        if k.shape[0] < 4:
            return 0.0
        changes = (np.diff(k, axis=1) != 0).sum(axis=1)
        detailed = changes >= 3
        same = (k[1:] == k[:-1]).mean(axis=1) >= 0.97
        pair_detailed = detailed[:-1] & detailed[1:]
        if pair_detailed.sum() < 4:
            return 0.0
        return float((same & pair_detailed).sum() / pair_detailed.sum())

    rows, cols = axis_ratio(key), axis_ratio(key.T)
    return {"ratio": round(min(rows, cols), 4), "rows": round(rows, 4), "cols": round(cols, 4)}


def checker_ratio(im: Image.Image) -> float:
    """P3: share of opaque 2x2 blocks that form a two-color checkerboard (ordered-dither signature)."""
    a = np.asarray(im.convert("RGBA"))
    op = a[..., 3] >= 128
    k = (a[..., 0].astype(np.int64) << 16) | (a[..., 1].astype(np.int64) << 8) | a[..., 2].astype(np.int64)
    if k.shape[0] < 2 or k.shape[1] < 2:
        return 0.0
    p, q, r, s = k[:-1, :-1], k[:-1, 1:], k[1:, :-1], k[1:, 1:]
    allop = op[:-1, :-1] & op[:-1, 1:] & op[1:, :-1] & op[1:, 1:]
    chk = allop & (p == s) & (q == r) & (p != q)
    n = int(allop.sum())
    return round(float(chk.sum()) / n, 4) if n else 0.0


def orphan_stats(im: Image.Image) -> dict:
    """P2: isolated pixels (no 8-neighbour of the same color; #000000 outline ignored) over opaque area.

    ``flat`` counts the worst kind: an isolated pixel whose 8 neighbours are all one and the same color (a
    speck inside a flat region)."""
    arr = np.asarray(im.convert("RGBA"))
    opaque = arr[..., 3] >= 128
    pts, nonblack = _orphans(arr, opaque)
    h, w = opaque.shape
    rgb = arr[..., :3].astype(np.int64)
    key = np.where(opaque, (rgb[..., 0] << 16) | (rgb[..., 1] << 8) | rgb[..., 2], -1)
    pad = np.pad(key, 1, constant_values=-1)
    flat = detached = 0
    for x, y in pts:
        nb = pad[y:y + 3, x:x + 3].ravel()
        nb = np.delete(nb, 4)
        if nb[0] >= 0 and (nb == nb[0]).all():
            flat += 1
        elif (nb < 0).all():
            detached += 1  # a speck floating in transparency
    return {"orphans": len(pts), "ratio": round(len(pts) / max(1, nonblack), 4), "flat": flat,
            "flat_ratio": round(flat / max(1, nonblack), 4), "detached": detached,
            "detached_ratio": round(detached / max(1, nonblack), 4), "pixels": pts[:MAX_PIXELS_LISTED]}


def key_residue_mask(im: Image.Image, key_rgb, max_dist: float = 0.05) -> np.ndarray:
    """P9: opaque pixels that are (nearly) the chroma-key / background color, anywhere in the sprite."""
    a = np.asarray(im.convert("RGBA"))
    op = a[..., 3] >= 128
    if not op.any():
        return op
    d = np.sqrt(((_lab(a[..., :3]) - srgb_to_oklab(np.asarray(key_rgb, dtype=float))) ** 2).sum(axis=-1))
    return op & (d <= max_dist)


def key_hue_mask(im: Image.Image, key_rgb) -> np.ndarray:
    """T1-2 / P9: key-hued pixels anywhere in the sprite: blends of the background into an edge (fringe, see
    :func:`mode8.pixelize.key_hue_fringe`) and key-hued specks of 1 to 3 px on the silhouette edge."""
    from .pixelize import _neighbors_any, key_hue_fringe, label_components

    a = np.asarray(im.convert("RGBA"))
    op = a[..., 3] >= 128
    if not op.any():
        return op
    lab = _lab(a[..., :3])
    fringe, keyed, _ = key_hue_fringe(lab, op, key_rgb)
    out = fringe.copy()
    if keyed.any():
        labels, n = label_components(keyed, 4)
        if n:
            cnt = np.bincount(labels.ravel(), minlength=n + 1)
            edge = np.bincount(labels.ravel(), weights=(_neighbors_any(~op) & keyed).ravel(), minlength=n + 1)
            small = np.flatnonzero((cnt <= 3) & (edge > 0))
            small = small[small > 0]
            if len(small):
                out |= np.isin(labels, small)
    return out


def frame_sides(im: Image.Image, transparent: bool) -> list[str]:
    """P9: sides with a drawn frame or border (opaque art), or a kept background (transparent art)."""
    a = np.asarray(im.convert("RGBA"))
    h, w = a.shape[:2]
    if h < 8 or w < 8:
        return []
    op = a[..., 3] >= 128
    if transparent:
        cov = {"top": op[0].mean(), "bottom": op[-1].mean(), "left": op[:, 0].mean(), "right": op[:, -1].mean()}
        sides = [k for k, v in cov.items() if v >= 0.9]
        return sides if len(sides) >= 3 else []
    from .pixelize import detect_frame

    fr = detect_frame(a[..., :3], max_frac=max(2, int(min(h, w) * 0.06)) / min(h, w), uniform=0.9, contrast=0.1)
    return list(fr["sides"])


def outline_double_share(im: Image.Image, dark_l: float = 0.3) -> dict:
    """P8: how much of the silhouette is outlined twice (a dark ring with a dark ring inside it).

    ``outline`` is the dark share of the boundary; ``uniform`` the share of the boundary in its single most
    common color (an added outline is one color); ``double`` the share of dark boundary pixels whose inward
    4-neighbours are dark as well, in a different color (a second line, not a dark body)."""
    a = np.asarray(im.convert("RGBA"))
    op = a[..., 3] >= 128
    if op.sum() < 16:
        return {"outline": 0.0, "double": 0.0, "uniform": 0.0}
    p = np.pad(~op, 1, constant_values=True)
    edge = op & (p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:])
    L = _lab(a[..., :3])[..., 0]
    dark = op & (L <= dark_l)
    de = edge & dark
    if not edge.any():
        return {"outline": 0.0, "double": 0.0, "uniform": 0.0}
    outline = float(de.sum() / edge.sum())
    k = (a[..., 0].astype(np.int64) << 16) | (a[..., 1].astype(np.int64) << 8) | a[..., 2]
    _, cnt = np.unique(k[edge], return_counts=True)
    uniform = float(cnt.max() / edge.sum())
    inner = op & ~edge
    h, w = op.shape
    dbl = 0
    tot = 0
    for y, x in zip(*np.nonzero(de)):
        nb = [(y + dy, x + dx) for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1))
              if 0 <= y + dy < h and 0 <= x + dx < w and inner[y + dy, x + dx]]
        if not nb:
            continue
        tot += 1
        # doubled = a dark ring of another color right inside (the art's own line); a dark body is not
        if all(dark[q] for q in nb) and any(k[q] != k[y, x] for q in nb):
            dbl += 1
    return {"outline": round(outline, 4), "double": round(dbl / tot, 4) if tot else 0.0, "uniform": round(uniform, 4)}


def subject_margins(im: Image.Image) -> dict | None:
    """P10: margins between the opaque subject and the canvas edges."""
    a = np.asarray(im.convert("RGBA"))
    op = a[..., 3] >= 128
    if not op.any():
        return None
    ys, xs = np.nonzero(op)
    h, w = op.shape
    m = {"left": int(xs.min()), "right": int(w - 1 - xs.max()), "top": int(ys.min()), "bottom": int(h - 1 - ys.max())}
    m["fill"] = round(float(max((xs.max() - xs.min() + 1) / w, (ys.max() - ys.min() + 1) / h)), 4)
    return m


def _longest_run(row: np.ndarray) -> int:
    if not row.any():
        return 0
    d = np.diff(np.concatenate(([0], row.astype(np.int8), [0])))
    return int((np.flatnonzero(d == -1) - np.flatnonzero(d == 1)).max())


def ground_shadow_band(im: Image.Image, dark_l: float = 0.45) -> dict:
    """P9: a baked ground shadow at 1x: one long dark run along the subject's bottom row that is much wider
    than anything a few rows up (feet stand apart; a shadow bar joins them).

    Wide feet are told apart from a bar by their shading: when three or more bottom rows are nearly as wide
    as the bottom run, a shadow is still two colors at most (``flat``: their share, at least 0.8), feet are not.
    Returns ``{"bottom_run", "above_run", "width", "dark", "flat", "found"}``."""
    a = np.asarray(im.convert("RGBA"))
    op = a[..., 3] >= 128
    if op.sum() < 32:
        return {"found": False}
    ys, xs = np.nonzero(op)
    y0, yb = int(ys.min()), int(ys.max())
    width = int(xs.max() - xs.min() + 1)
    hgt = yb - y0 + 1
    k = max(2, int(round(0.08 * hgt)))
    bottom = max(_longest_run(op[yb]), _longest_run(op[yb - 1]) if yb - 1 >= y0 else 0)
    ya = max(y0, yb - k)
    above = _longest_run(op[ya])
    L = _lab(a[..., :3])[..., 0]
    row = yb if _longest_run(op[yb]) >= bottom else yb - 1
    dark = float((L[row][op[row]] <= dark_l).mean())
    found = bottom >= 0.45 * width and bottom >= 1.6 * max(1, above) and dark >= 0.6 and bottom >= 6
    # T1-3: wide shaded feet (a mech's foot plates) are not a shadow. A baked shadow is a flat bar: in the rows
    # at the bottom that are nearly as wide as the bottom run, one color dominates; feet carry their own
    # highlights and several shades.
    flat = None
    if found:
        rows = []
        for y in range(yb, max(y0, yb - 6) - 1, -1):
            if _longest_run(op[y]) >= 0.8 * bottom:
                rows.append(y)
            else:
                break
        k8 = (a[..., 0].astype(np.int64) << 16) | (a[..., 1].astype(np.int64) << 8) | a[..., 2]
        px = np.concatenate([k8[y][op[y]] for y in rows]) if rows else np.zeros(0, dtype=np.int64)
        if len(px):
            _, cnt = np.unique(px, return_counts=True)
            cnt = np.sort(cnt)[::-1]
            flat = float(cnt[:2].sum() / len(px))  # two colors: a dithered shadow is still a flat bar
            if len(rows) >= 3 and flat < 0.8:
                found = False
    return {"bottom_run": bottom, "above_run": above, "width": width, "dark": round(dark, 3),
            "flat": None if flat is None else round(flat, 3), "found": bool(found)}


def color_stats(im: Image.Image) -> dict:
    """P7: color count, colors under 4 px and the closest pair (OKLab)."""
    a = np.asarray(im.convert("RGBA"))
    op = a[..., 3] >= 128
    if not op.any():
        return {"colors": 0, "rare": 0, "min_dist": None}
    cols, cnt = np.unique(a[..., :3][op].reshape(-1, 3), axis=0, return_counts=True)
    lab = _lab(cols)
    md = None
    if len(cols) >= 2:
        d = np.sqrt(((lab[:, None] - lab[None]) ** 2).sum(-1))
        np.fill_diagonal(d, np.inf)
        md = round(float(d.min()), 4)
    return {"colors": int(len(cols)), "rare": int((cnt < 4).sum()), "min_dist": md}


def tile_wrap_stats(im: Image.Image) -> dict:
    """Section 1.2 T1/T2 for a tile meant to repeat.

    ``seam``: mean OKLab difference across the wrap (last column to first, last row to first) divided by the
    mean difference between interior neighbours (about 1 for a seamless tile; a visible seam is 2 and up).
    ``lattice``: lightness spread of the tile blurred to a quarter of its size, wrapped (a dark corner or one
    dominant blob reads as a grid when tiled; flat-lit textures stay under 0.03)."""
    a = np.asarray(im.convert("RGB")).astype(float)
    lab = _lab(a)
    dx = np.sqrt(((lab[:, 1:] - lab[:, :-1]) ** 2).sum(-1)).mean()
    dy = np.sqrt(((lab[1:] - lab[:-1]) ** 2).sum(-1)).mean()
    wx = np.sqrt(((lab[:, 0] - lab[:, -1]) ** 2).sum(-1)).mean()
    wy = np.sqrt(((lab[0] - lab[-1]) ** 2).sum(-1)).mean()
    seam = max(wx / max(dx, 1e-6), wy / max(dy, 1e-6))
    L = lab[..., 0]
    h, w = L.shape
    r = max(2, min(h, w) // 8)
    k = np.ones(2 * r + 1) / (2 * r + 1)
    big = np.pad(L, r, mode="wrap")
    bl = np.apply_along_axis(lambda v: np.convolve(v, k, mode="valid"), 1, big)
    bl = np.apply_along_axis(lambda v: np.convolve(v, k, mode="valid"), 0, bl)
    # periodicity: the tile repeating inside itself (a sheet of small tiles) shows as a strong peak of its
    # circular autocorrelation away from the origin
    z = L - L.mean()
    f = np.fft.fft2(z)
    ac = np.real(np.fft.ifft2(f * np.conj(f)))
    ac /= max(ac[0, 0], 1e-9)
    yy, xx = np.mgrid[0:h, 0:w]
    dy, dx = np.minimum(yy, h - yy), np.minimum(xx, w - xx)
    away = np.hypot(dy, dx) > max(2.0, min(h, w) / 8)
    period = float(ac[away].max()) if away.any() else 0.0
    return {"seam": round(float(seam), 3), "lattice": round(float(bl.std()), 4), "periodicity": round(period, 4)}
