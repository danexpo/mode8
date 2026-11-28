"""mode8.quality: Advisory pixel-art quality linter (orphan pixels, silhouette jaggies, ramp harmony).

Unlike :mod:`mode8.lint` (hard sprite *contract* checks), these rules are craft heuristics. They
never fail a pipeline on their own; they return warnings plus an experimental 0..10 score.

  * ``orphan_pixels`` - opaque non-black pixels with no 8-connected neighbour of the exact same
    color (single-pixel noise). The ``#000000`` outer outline is ignored.
  * ``jaggies`` - kinks in the four outer silhouette profiles (top / bottom / left / right). Each
    profile is run-length encoded into staircase runs; a run that is a local spike or dip of at
    least 2 px against both neighbours while all three step the same +-1 direction (e.g. ``3, 1, 3``
    or ``1, 4, 1``) is a kink. Clean lines (``2, 2, 2``), 1:1 diagonals and smooth curves whose
    run lengths change monotonically (``4, 2, 1, 1, 2, 4``) produce no kinks.
  * ``ramp_harmony`` - groups the used (or supplied) colors into ramps with
    :func:`mode8.recolor.ramp_groups` and checks OKLab lightness steps, near-duplicate colors and
    rarely used colors.
"""
from __future__ import annotations

import os

import numpy as np
from PIL import Image

from .pixelize import load_palette, resolve_palette, srgb_to_oklab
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
    if isinstance(palette, (str, os.PathLike)):
        arr = load_palette(resolve_palette(str(palette)))
    else:
        arr = np.asarray(palette, dtype=np.int64).reshape(-1, 3)
    return list(dict.fromkeys(tuple(int(v) for v in row) for row in arr))


def _ramp_harmony(arr: np.ndarray, opaque: np.ndarray, palette) -> dict:
    rgb = arr[..., :3][opaque].reshape(-1, 3)
    counts: dict[tuple[int, int, int], int] = {}
    if len(rgb):
        uniq, cnt = np.unique(rgb, axis=0, return_counts=True)
        counts = {tuple(int(v) for v in u): int(c) for u, c in zip(uniq, cnt)}
    if palette is not None:
        cols = [c for c in _palette_colors(palette) if c != (0, 0, 0)]
    else:
        cols = sorted(c for c in counts if c != (0, 0, 0))

    ramps = ramp_groups(cols) if cols else []
    steps: list[dict] = []
    for ramp in ramps:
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
    max_orphan_ratio: float = 0.015,
    max_jaggy_kinks: int | None = None,
) -> dict:
    """Run the advisory quality rules on `im` and return ``{pass, score, issues, metrics, ...}``.

    `palette` (path / bundled name / (N, 3) array) switches ``ramp_harmony`` to judge the palette's
    colors instead of only the colors present in `im`. `max_jaggy_kinks` defaults to
    ``max(1, (w + h) // 32)``. The score (0..10) is experimental and advisory only.
    """
    if rules is None:
        active = list(QUALITY_RULES)
    else:
        if isinstance(rules, str):
            rules = [rules]
        bad = [r for r in rules if r not in QUALITY_RULES]
        if bad:
            raise ValueError(f"unknown quality rule(s) {bad}; choose from {', '.join(QUALITY_RULES)}")
        active = [r for r in QUALITY_RULES if r in rules]
    max_orphan_ratio = float(max_orphan_ratio)
    if not max_orphan_ratio >= 0.0:
        raise ValueError(f"max_orphan_ratio must be >= 0, got {max_orphan_ratio}")
    if max_jaggy_kinks is not None and int(max_jaggy_kinks) < 0:
        raise ValueError(f"max_jaggy_kinks must be >= 0, got {max_jaggy_kinks}")

    arr = np.asarray(im.convert("RGBA"))
    if arr.ndim != 3:  # 0-sized images can come back without the channel axis
        arr = np.zeros((im.height, im.width, 4), dtype=np.uint8)
    h, w = arr.shape[:2]
    opaque = arr[..., 3] >= 128

    issues: list[dict] = []
    metrics = {
        "orphan_pixels": 0,
        "orphan_ratio": 0.0,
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
        metrics["orphan_pixels"] = len(pts)
        metrics["orphan_ratio"] = round(ratio, 4)
        if pts and ratio > max_orphan_ratio:
            issues.append({
                "rule": "orphan_pixels",
                "severity": "warn",
                "msg": f"{len(pts)} orphan pixel(s) ({ratio:.1%} of non-black pixels) have no same-color neighbour",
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
