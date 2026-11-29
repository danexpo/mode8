"""mode8.pixelize: Snap high-res diffusion renders onto an exact pixel grid, key alpha BEFORE
palette quantization, and map every opaque pixel perceptually onto a locked game palette."""
from __future__ import annotations

from .errors import InputError
from .limits import check_size

import os
import re
import numpy as np
from PIL import Image


def load_palette(path: str) -> np.ndarray:
    """Load a palette from .gpl, .hex, .txt, or an image's unique opaque colors as (N, 3) uint8."""
    if path.lower().endswith((".png", ".gif", ".bmp", ".webp")):
        arr = np.asarray(Image.open(path).convert("RGBA"))
        rgb = arr[..., :3][arr[..., 3] > 0]
        if len(rgb) == 0:
            raise InputError(f"no opaque colors in palette image {path}")
        return np.unique(rgb.reshape(-1, 3), axis=0)
    cols: list[tuple[int, int, int]] = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = re.match(r"^\s*(\d+)\s+(\d+)\s+(\d+)", line)
            if m:
                cols.append(tuple(int(v) for v in m.groups()))
                continue
            m = re.match(r"^\s*#?([0-9a-fA-F]{6})\b", line)
            if m:
                h = m.group(1)
                cols.append((int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)))
    if not cols:
        raise InputError(f"no colors found in palette {path}")
    return np.array(list(dict.fromkeys(cols)), dtype=np.uint8)


def load_palette_set(path: str) -> set[tuple[int, int, int]]:
    arr = load_palette(path)
    return {tuple(int(v) for v in row) for row in arr}


def estimate_block(rgb: np.ndarray) -> float:
    """Estimate native pixel block size from edge periodicity."""
    gray = rgb.mean(axis=2)
    h, w = gray.shape
    gx = np.abs(np.diff(gray, axis=1)).mean(axis=0)
    gy = np.abs(np.diff(gray, axis=0)).mean(axis=1)
    best_b, best_s = 1.0, -1.0
    for b in range(4, min(65, min(h, w) // 8)):
        sx = gx[b - 1 :: b].mean() / (gx.mean() + 1e-6)
        sy = gy[b - 1 :: b].mean() / (gy.mean() + 1e-6)
        score = sx + sy
        if score > best_s:
            best_s, best_b = score, float(b)
    return best_b


def downsample(rgb: np.ndarray, alpha: np.ndarray, bw: float, bh: float) -> tuple[np.ndarray, np.ndarray]:
    """Sample the central region of each grid cell using median RGB to avoid edge blur/mixels."""
    h, w = rgb.shape[:2]
    tw = max(1, int(round(w / bw)))
    th = max(1, int(round(h / bh)))
    out = np.zeros((th, tw, 3), dtype=np.uint8)
    out_a = np.full((th, tw), 255, dtype=np.uint8)
    for y in range(th):
        y0, y1 = int(round(y * bh)), int(round((y + 1) * bh))
        my = max(0, (y1 - y0) // 4)
        ys = slice(y0 + my, max(y0 + my + 1, y1 - my))
        for x in range(tw):
            x0, x1 = int(round(x * bw)), int(round((x + 1) * bw))
            mx = max(0, (x1 - x0) // 4)
            xs = slice(x0 + mx, max(x0 + mx + 1, x1 - mx))
            cell_a = alpha[ys, xs]
            if np.median(cell_a) < 128:
                out_a[y, x] = 0
            else:
                out[y, x] = np.median(rgb[ys, xs].reshape(-1, 3), axis=0).astype(np.uint8)
    return out, out_a


METRICS = ("redmean", "oklab")
DITHERS = ("none", "bayer2", "bayer4", "checker")

_BAYER2 = np.array([[0, 2], [3, 1]], dtype=float)
_BAYER4 = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]], dtype=float)
_CHECKER = np.array([[0, 1], [1, 0]], dtype=float)

_LMS = np.array([
    [0.4122214708, 0.5363325363, 0.0514459929],
    [0.2119034982, 0.6806995451, 0.1073969566],
    [0.0883024619, 0.2817188376, 0.6299787005],
])
_LAB = np.array([
    [0.2104542553, 0.7936177850, -0.0040720468],
    [1.9779984951, -2.4285922050, 0.4505937099],
    [0.0259040371, 0.7827717662, -0.8086757660],
])


def srgb_to_oklab(rgb: np.ndarray) -> np.ndarray:
    """Convert (..., 3) sRGB values in 0..255 to OKLab (L in 0..1)."""
    c = np.asarray(rgb, dtype=float) / 255.0
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    lms = np.cbrt(lin @ _LMS.T)
    return lms @ _LAB.T


def _palette_distances(rgb: np.ndarray, pal: np.ndarray, metric: str) -> np.ndarray:
    """Return an (N, P) distance matrix between N pixels and P palette colors."""
    if metric not in METRICS:
        raise InputError(f"unknown metric {metric!r}; expected one of {METRICS}")
    p = np.asarray(rgb, dtype=float).reshape(-1, 1, 3)
    q = np.asarray(pal, dtype=float).reshape(1, -1, 3)
    if metric == "oklab":
        return ((srgb_to_oklab(p) - srgb_to_oklab(q)) ** 2).sum(axis=-1)
    rmean = (p[..., 0] + q[..., 0]) * 0.5
    return (
        (2.0 + rmean / 256.0) * (p[..., 0] - q[..., 0]) ** 2
        + 4.0 * (p[..., 1] - q[..., 1]) ** 2
        + (2.0 + (255.0 - rmean) / 256.0) * (p[..., 2] - q[..., 2]) ** 2
    )


def nearest_palette(rgb: np.ndarray, pal: np.ndarray, metric: str = "redmean") -> np.ndarray:
    """Map every pixel to the nearest palette color (perceptual redmean RGB or OKLab distance)."""
    pal = np.asarray(pal, dtype=np.uint8).reshape(-1, 3)
    d = _palette_distances(rgb, pal, metric)
    return pal[d.argmin(axis=1)].reshape(np.shape(rgb))


def dither_threshold(shape: tuple[int, int], dither: str) -> np.ndarray:
    """Return an (H, W) ordered-dither offset map centred on 0 in the range (-0.5, 0.5)."""
    if dither not in DITHERS:
        raise InputError(f"unknown dither {dither!r}; expected one of {DITHERS}")
    h, w = shape
    if dither == "none":
        return np.zeros((h, w))
    mat = {"bayer2": _BAYER2, "bayer4": _BAYER4, "checker": _CHECKER}[dither]
    n = mat.size
    norm = (mat + 0.5) / n - 0.5
    if dither == "checker":
        norm = mat * 0.5 - 0.25
    reps = (-(-h // mat.shape[0]), -(-w // mat.shape[1]))
    return np.tile(norm, reps)[:h, :w]


def _dither_spread(pal: np.ndarray) -> float:
    """Typical gap between neighbouring palette colors (RGB units), used to scale dither offsets."""
    pal = np.asarray(pal, dtype=float).reshape(-1, 3)
    if len(pal) < 2:
        return 0.0
    d = np.sqrt(((pal[:, None] - pal[None]) ** 2).sum(axis=-1))
    np.fill_diagonal(d, np.inf)
    return float(np.median(d.min(axis=1)))


def snap_to_palette(
    rgb: np.ndarray,
    alpha: np.ndarray,
    pal: np.ndarray,
    metric: str = "redmean",
    dither: str = "none",
) -> np.ndarray:
    """Snap opaque pixels onto `pal`, applying ordered dithering to opaque pixels only."""
    if dither not in DITHERS:
        raise InputError(f"unknown dither {dither!r}; expected one of {DITHERS}")
    out = np.asarray(rgb, dtype=np.uint8).copy()
    opaque = np.asarray(alpha) > 0
    if not opaque.any():
        return out
    src = out.astype(float)
    if dither != "none":
        offs = dither_threshold(out.shape[:2], dither) * _dither_spread(pal)
        src = np.clip(src + offs[..., None], 0, 255)
    out[opaque] = nearest_palette(src[opaque], pal, metric)
    return out


def kmeans_centroids(rgb: np.ndarray, k: int, iters: int = 20) -> np.ndarray | None:
    """Return a deterministic (k, 3) uint8 k-means palette, or None if rgb already has <= k colors."""
    if int(k) < 1:
        raise InputError(f"k must be >= 1, got {k}")
    px = rgb.reshape(-1, 3).astype(float)
    uniq = np.unique(px, axis=0)
    if len(uniq) <= k:
        return None
    rng = np.random.default_rng(0)
    cent = uniq[rng.choice(len(uniq), k, replace=False)]
    for _ in range(iters):
        lab = ((px[:, None] - cent[None]) ** 2).sum(axis=2).argmin(axis=1)
        for i in range(k):
            if (lab == i).any():
                cent[i] = px[lab == i].mean(axis=0)
    return np.clip(cent.round(), 0, 255).astype(np.uint8)


def kmeans_palette(rgb: np.ndarray, k: int, iters: int = 20, metric: str = "redmean") -> np.ndarray:
    cent = kmeans_centroids(rgb, k, iters)
    if cent is None:
        return rgb
    return nearest_palette(rgb, cent, metric)


# ---------------------------------------------------------------------------
# Adaptive chroma-key selection + edge despill
# ---------------------------------------------------------------------------

KEY_CANDIDATES: dict[str, tuple[int, int, int]] = {
    "magenta": (255, 0, 255),
    "green": (0, 255, 0),
    "cyan": (0, 255, 255),
    "blue": (0, 0, 255),
    "yellow": (255, 255, 0),
    "orange": (255, 128, 0),
}
# Candidates whose palette margin is within this OKLab distance of the best one count as a tie; ties go to
# the earliest candidate (magenta first), the background diffusion models reproduce most faithfully.
KEY_TIE_TOL = 0.01


def _key_margins(palette: np.ndarray, keys: dict[str, tuple[int, int, int]]) -> dict[str, float]:
    pal = np.asarray(palette, dtype=np.uint8).reshape(-1, 3)
    lab = srgb_to_oklab(pal)
    out: dict[str, float] = {}
    for name, rgb in keys.items():
        d = np.sqrt(((lab - srgb_to_oklab(np.array(rgb, dtype=float))) ** 2).sum(axis=-1))
        out[name] = float(d.min())
    return out


def pick_key_color(palette: np.ndarray | None) -> tuple[tuple[int, int, int], str, float]:
    """Choose the chroma-key background that sits furthest (OKLab) from every color in `palette`.

    Returns `(rgb, name, margin)` where `margin` is the chosen key's minimum OKLab distance to the
    palette. Without a palette the classic magenta key is returned with margin 1.0.
    """
    if palette is None or np.asarray(palette).size == 0:
        return KEY_CANDIDATES["magenta"], "magenta", 1.0
    margins = _key_margins(palette, KEY_CANDIDATES)
    best = max(margins.values())
    name = next(n for n in KEY_CANDIDATES if margins[n] >= best - KEY_TIE_TOL)
    return KEY_CANDIDATES[name], name, margins[name]


def parse_key_color(
    spec: str | tuple[int, int, int] | None,
    palette: np.ndarray | None = None,
) -> tuple[tuple[int, int, int], str, float]:
    """Resolve a key spec (`None`/`"auto"`, a :data:`KEY_CANDIDATES` name, `"#rrggbb"` or `(r, g, b)`).

    Returns `(rgb, name, margin)`; explicit keys report their OKLab margin against `palette`
    (1.0 without a palette). Non-candidate colors are named `"custom"`.
    """
    if spec is None or (isinstance(spec, str) and spec.strip().lower() in ("", "auto")):
        return pick_key_color(palette)
    if isinstance(spec, str):
        s = spec.strip().lower()
        if s in KEY_CANDIDATES:
            rgb = KEY_CANDIDATES[s]
        else:
            m = re.fullmatch(r"#?([0-9a-f]{6})", s)
            if not m:
                raise InputError(
                    f"unknown key color {spec!r}; expected auto, {', '.join(KEY_CANDIDATES)} or #rrggbb"
                )
            h = m.group(1)
            rgb = (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    else:
        try:
            vals = [int(v) for v in spec]
        except (TypeError, ValueError):
            raise InputError(f"key color must be a name, #rrggbb or an (r, g, b) tuple, got {spec!r}") from None
        if len(vals) != 3 or any(v < 0 or v > 255 for v in vals):
            raise InputError(f"key color must be three 0..255 integers, got {spec!r}")
        rgb = (vals[0], vals[1], vals[2])
    name = next((n for n, c in KEY_CANDIDATES.items() if c == rgb), "custom")
    if palette is None or np.asarray(palette).size == 0:
        return rgb, name, 1.0
    return rgb, name, _key_margins(palette, {name: rgb})[name]


def key_hex(key: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % tuple(int(v) for v in key)


_DIRS4 = ((-1, 0), (1, 0), (0, -1), (0, 1))


def _shift(arr: np.ndarray, dy: int, dx: int, fill) -> np.ndarray:
    """Return `out[y, x] = arr[y + dy, x + dx]` (out-of-bounds -> `fill`)."""
    h, w = arr.shape[:2]
    out = np.full_like(arr, fill)
    ys = slice(max(0, -dy), min(h, h - dy))
    xs = slice(max(0, -dx), min(w, w - dx))
    ys2 = slice(max(0, dy), min(h, h + dy))
    xs2 = slice(max(0, dx), min(w, w + dx))
    out[ys, xs] = arr[ys2, xs2]
    return out


def despill_edges(
    rgb: np.ndarray,
    alpha: np.ndarray,
    key: tuple[int, int, int],
    threshold: float = 0.45,
    line_tol: float = 0.15,
) -> tuple[np.ndarray, np.ndarray]:
    """Remove chroma-key fringe from the 1px silhouette boundary.

    Boundary pixels are opaque (alpha >= 128) pixels with a transparent 4-neighbour. Each one is
    compared against its 4-connected interior neighbours `C` (opaque pixels not touching transparency,
    or any opaque neighbour further from `key`). When the pixel `P` lies on the C -> key segment
    (`t = dot(P - C, K - C) / |K - C|^2 >= 0.25` and within `line_tol * |K - C|` of the segment) it is a
    genuine key blend: `t >= threshold` drops it (alpha 0), otherwise its color is restored to `C`.
    Interior pixels, non-blended boundary colors and boundary pixels with no usable neighbour are
    never altered. Returns new `(rgb, alpha)` arrays.
    """
    rgb_out = np.array(rgb, dtype=np.uint8, copy=True)
    a_out = np.array(alpha, dtype=np.uint8, copy=True)
    opaque = a_out >= 128
    if not opaque.any() or opaque.all():
        return rgb_out, a_out
    trans = ~opaque
    touches = np.zeros_like(opaque)
    for dy, dx in _DIRS4:
        touches |= _shift(trans, dy, dx, False)
    boundary = opaque & touches
    if not boundary.any():
        return rgb_out, a_out
    interior = opaque & ~touches
    P = rgb_out.astype(float)
    K = np.array(key, dtype=float)
    p_key = np.sqrt(((P - K) ** 2).sum(axis=-1))
    best_dist = np.full(opaque.shape, np.inf)
    best_t = np.zeros(opaque.shape)
    best_c = np.zeros_like(P)
    for dy, dx in _DIRS4:
        C = _shift(P, dy, dx, 0.0)
        n_op = _shift(opaque, dy, dx, False)
        n_int = _shift(interior, dy, dx, False)
        n_key = _shift(p_key, dy, dx, 0.0)
        usable = boundary & n_op & (n_int | (n_key > p_key + 1e-6))
        if not usable.any():
            continue
        kc = K - C
        kc2 = (kc ** 2).sum(axis=-1)
        t = ((P - C) * kc).sum(axis=-1) / (kc2 + 1e-9)
        t = np.clip(t, 0.0, 1.0)
        proj = C + t[..., None] * kc
        dist = np.sqrt(((P - proj) ** 2).sum(axis=-1))
        tol = np.maximum(10.0, line_tol * np.sqrt(kc2))
        blend = usable & (t >= 0.25) & (dist <= tol) & (kc2 > 1.0)
        better = blend & (dist < best_dist)
        best_dist = np.where(better, dist, best_dist)
        best_t = np.where(better, t, best_t)
        best_c = np.where(better[..., None], C, best_c)
    hit = np.isfinite(best_dist)
    drop = hit & (best_t >= threshold)
    fix = hit & ~drop
    rgb_out[fix] = np.clip(np.round(best_c[fix]), 0, 255).astype(np.uint8)
    a_out[drop] = 0
    rgb_out[drop] = 0
    return rgb_out, a_out


def key_alpha(rgb: np.ndarray, alpha: np.ndarray, key: tuple[int, int, int], tol: int) -> np.ndarray:
    mask = np.abs(rgb.astype(int) - np.array(key)).max(axis=-1) <= tol
    out_a = alpha.copy()
    out_a[mask] = 0
    return out_a


def _flood_from(seed_mask: np.ndarray, allowed: np.ndarray) -> np.ndarray:
    """4-connected flood fill of `allowed` starting from `seed_mask` (vectorized iterative dilation)."""
    reach = seed_mask & allowed
    while True:
        grow = reach.copy()
        grow[1:, :] |= reach[:-1, :]
        grow[:-1, :] |= reach[1:, :]
        grow[:, 1:] |= reach[:, :-1]
        grow[:, :-1] |= reach[:, 1:]
        grow &= allowed
        if np.array_equal(grow, reach):
            return reach
        reach = grow


def corner_alpha(rgb: np.ndarray, alpha: np.ndarray, tol: int = 18) -> np.ndarray:
    """Key out the background connected to each image corner.

    Each corner floods 4-connected pixels whose color is within `tol` of THAT corner's seed color
    (not of the previous neighbour), so smooth gradients can never creep into the sprite body.
    """
    h, w = rgb.shape[:2]
    out_a = alpha.copy()
    rgb_i = rgb.astype(int)
    for y, x in {(0, 0), (0, w - 1), (h - 1, 0), (h - 1, w - 1)}:
        allowed = np.abs(rgb_i - rgb_i[y, x]).max(axis=-1) <= tol
        allowed[y, x] = True
        seed = np.zeros((h, w), dtype=bool)
        seed[y, x] = True
        out_a[_flood_from(seed, allowed)] = 0
    return out_a


def list_bundled_palettes() -> list[str]:
    """Return sorted stems of all bundled `.gpl` palettes."""
    pkg = os.path.dirname(os.path.abspath(__file__))
    dirs = [os.path.join(os.path.dirname(pkg), "artkit", "palettes"), os.path.join(pkg, "palettes")]
    return sorted({f[:-4] for d in dirs if os.path.isdir(d) for f in os.listdir(d) if f.endswith(".gpl")})


def resolve_palette(name_or_path: str) -> str:
    """Resolve an existing palette file path, or a bundled palette by stem/filename.

    Bundled palettes live in `artkit/palettes/` at the repository root (next to the package). An unknown
    palette is an :class:`~mode8.errors.InputError` (a ``ValueError``; CLI exit 2, Studio 400).
    """
    if os.path.isfile(name_or_path):
        return name_or_path
    base = os.path.basename(name_or_path)
    stem = base.rsplit(".", 1)[0] if "." in base else base
    pkg = os.path.dirname(os.path.abspath(__file__))
    dirs = [os.path.join(os.path.dirname(pkg), "artkit", "palettes"), os.path.join(pkg, "palettes")]
    for d in dirs:
        for cand in (base, stem + ".gpl"):
            p = os.path.join(d, cand)
            if os.path.isfile(p):
                return p
    avail = sorted(
        {f[:-4] for d in dirs if os.path.isdir(d) for f in os.listdir(d) if f.endswith(".gpl")}
    )
    raise InputError(
        f"palette {name_or_path!r} not found as a file or bundled palette; available: {', '.join(avail) or 'none'}"
    )


_HEX_COLOR_RE = re.compile(r"#?([0-9a-fA-F]{6})")


def palette_colors(palette) -> np.ndarray | None:
    """The one palette resolver behind every public function's ``palette`` argument.

    * ``None`` -> ``None`` (no palette);
    * a bundled palette name (``"pico8"``) or a palette file path (``.gpl`` / ``.hex`` / ``.txt`` / image),
      as :func:`resolve_palette` + :func:`load_palette`;
    * a color list / array: ``[[r, g, b], ...]``, ``(r, g, b)`` tuples, ``"#rrggbb"`` strings, RGBA rows
      (alpha ignored) or a flat ``[r, g, b, r, g, b, ...]`` list.

    Returns the unique colors in first-seen order as an ``(N, 3)`` ``uint8`` array. An unknown palette
    name or a malformed color list is an :class:`~mode8.errors.InputError`.
    """
    if palette is None:
        return None
    if isinstance(palette, (str, os.PathLike)):
        return load_palette(resolve_palette(os.fspath(palette)))
    if isinstance(palette, np.ndarray):
        rows = palette.tolist()
    else:
        try:
            rows = list(palette)
        except TypeError:
            raise InputError(f"palette must be a palette name, a path or a list of colors, got "
                             f"{type(palette).__name__}") from None
    if rows and all(isinstance(v, (int, np.integer)) and not isinstance(v, bool) for v in rows):
        if len(rows) % 3:
            raise InputError("a flat palette color list needs a multiple of 3 values (r, g, b, ...)")
        rows = [rows[i:i + 3] for i in range(0, len(rows), 3)]
    cols: list[tuple[int, int, int]] = []
    for row in rows:
        if isinstance(row, str):
            m = _HEX_COLOR_RE.fullmatch(row.strip())
            if not m:
                raise InputError(f"invalid palette color {row[:40]!r}: use '#rrggbb' or [r, g, b]")
            h = m.group(1)
            cols.append((int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)))
            continue
        try:
            vals = [v for v in row]
        except TypeError:
            raise InputError(f"invalid palette color {row!r}: use '#rrggbb' or [r, g, b]") from None
        if len(vals) not in (3, 4) or not all(
                isinstance(v, (int, np.integer)) and not isinstance(v, bool) and 0 <= int(v) <= 255
                for v in vals[:3]):
            raise InputError(f"invalid palette color {vals!r}: use '#rrggbb' or [r, g, b] with 0..255 integers")
        cols.append((int(vals[0]), int(vals[1]), int(vals[2])))
    if not cols:
        raise InputError("palette has no colors")
    return np.array(list(dict.fromkeys(cols)), dtype=np.uint8).reshape(-1, 3)


def pixelize_image(
    im: Image.Image,
    size: tuple[int, int] | None = None,
    block: float | None = None,
    palette=None,
    colors: int | None = None,
    key_color: tuple[int, int, int] | None = None,
    key_tol: int = 55,
    bg: str | None = None,
    metric: str = "redmean",
    dither: str = "none",
    despill: bool = False,
) -> tuple[Image.Image, dict]:
    """In-memory core: downsample, key background BEFORE palette quantization, return binary-alpha RGBA.

    `palette` is a bundled palette name, a palette file path or a color list / array
    (:func:`palette_colors`). `key_color` (an ``(r, g, b)`` chroma-key color, keyed within `key_tol`)
    makes that background transparent; with `despill=True` the silhouette edge is then despilled
    (:func:`despill_edges`) before palette snapping, so key-blended fringe never snaps onto sprite tones.
    """
    palette = palette_colors(palette)
    if metric not in METRICS:
        raise InputError(f"unknown metric {metric!r}; expected one of {METRICS}")
    if dither not in DITHERS:
        raise InputError(f"unknown dither {dither!r}; expected one of {DITHERS}")
    size = check_size(size)
    if colors is not None and int(colors) < 1:
        raise InputError(f"colors must be >= 1, got {colors}")
    arr = np.asarray(im.convert("RGBA"))
    rgb, alpha = arr[..., :3], arr[..., 3]
    h, w = rgb.shape[:2]
    if size:
        tw, th = size
        bw, bh = w / tw, h / th
    else:
        b = block or estimate_block(rgb)
        bw = bh = b
    out, out_a = downsample(rgb, alpha, bw, bh)
    # CRITICAL: Key background BEFORE palette quantization so magenta/corner colors never snap into sprite tones.
    if key_color is not None:
        out_a = key_alpha(out, out_a, tuple(key_color), key_tol)
        if despill:
            out, out_a = despill_edges(out, out_a, tuple(key_color))
    elif bg == "corners":
        out_a = corner_alpha(out, out_a)
    if palette is not None:
        out = snap_to_palette(out, out_a, np.asarray(palette, dtype=np.uint8), metric, dither)
    elif colors:
        opaque = out_a > 0
        cent = kmeans_centroids(out[opaque] if opaque.any() else out.reshape(-1, 3), colors)
        if cent is not None:
            out = snap_to_palette(out, out_a, cent, metric, dither)
    out[out_a == 0] = 0
    res = Image.fromarray(np.dstack([out, out_a]), "RGBA")
    opaque = out_a >= 128
    used = np.unique(out[opaque].reshape(-1, 3), axis=0) if opaque.any() else np.zeros((0, 3))
    info: dict = {
        "size": [res.width, res.height],
        "block": [round(bw, 2), round(bh, 2)],
        "colors_used": int(len(used)),
        "metric": metric,
        "dither": dither,
    }
    if palette is not None:
        info["palette_colors"] = int(len(palette))
    return res, info


def pixelize(
    source: str,
    dst: str,
    size: tuple[int, int] | None = None,
    block: float | None = None,
    palette=None,
    colors: int | None = None,
    key_color: tuple[int, int, int] | None = None,
    key_tol: int = 55,
    bg: str | None = None,
    preview: int = 0,
    metric: str = "redmean",
    dither: str = "none",
) -> dict:
    """Downsample, key background BEFORE palette quantization, and save crisp binary-alpha PNG."""
    from .errors import require_file

    with Image.open(require_file(source, "image")) as im:
        res, core = pixelize_image(
            im, size=size, block=block, palette=palette, colors=colors, key_color=key_color, key_tol=key_tol,
            bg=bg, metric=metric, dither=dither
        )
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    res.save(dst)
    info: dict = {"out": dst, **core}
    if preview > 1:
        pv = dst.rsplit(".", 1)[0] + f"_x{preview}.png"
        res.resize((res.width * preview, res.height * preview), Image.NEAREST).save(pv)
        info["preview"] = pv
    return info
