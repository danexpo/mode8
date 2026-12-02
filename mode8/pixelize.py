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
            raise InputError(f"no opaque colors in palette image {path}", param="palette")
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
        raise InputError(f"no colors found in palette {path}", param="palette")
    return np.array(list(dict.fromkeys(cols)), dtype=np.uint8)


def load_palette_set(path: str) -> set[tuple[int, int, int]]:
    arr = load_palette(path)
    return {tuple(int(v) for v in row) for row in arr}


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
        raise InputError(f"unknown metric {metric!r}; expected one of {METRICS}", param="metric")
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
        raise InputError(f"unknown dither {dither!r}; expected one of {DITHERS}", param="dither")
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
        raise InputError(f"unknown dither {dither!r}; expected one of {DITHERS}", param="dither")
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
        raise InputError(f"k must be >= 1, got {k}", param="colors")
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
                    f"unknown key color {spec!r}; expected auto, {', '.join(KEY_CANDIDATES)} or #rrggbb",
                    param="key_color",
                )
            h = m.group(1)
            rgb = (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    else:
        try:
            vals = [int(v) for v in spec]
        except (TypeError, ValueError):
            raise InputError(f"key color must be a name, #rrggbb or an (r, g, b) tuple, got {spec!r}", param="key_color") from None
        if len(vals) != 3 or any(v < 0 or v > 255 for v in vals):
            raise InputError(f"key color must be three 0..255 integers, got {spec!r}", param="key_color")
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


def _corner_key(rgb: np.ndarray, alpha: np.ndarray) -> tuple[int, int, int] | None:
    """Median color of the opaque image corners (the flat background `bg="transparent"` keys out)."""
    h, w = rgb.shape[:2]
    pts = [rgb[y, x] for y, x in ((0, 0), (0, w - 1), (h - 1, 0), (h - 1, w - 1)) if alpha[y, x] >= 128]
    if not pts:
        return None
    med = np.median(np.array(pts, dtype=float), axis=0)
    return (int(round(med[0])), int(round(med[1])), int(round(med[2])))


def list_bundled_palettes() -> list[str]:
    """Return sorted stems of all bundled `.gpl` palettes."""
    pkg = os.path.dirname(os.path.abspath(__file__))
    dirs = [os.path.join(pkg, "palettes"), os.path.join(os.path.dirname(pkg), "artkit", "palettes")]
    return sorted({f[:-4] for d in dirs if os.path.isdir(d) for f in os.listdir(d) if f.endswith(".gpl")})


def resolve_palette(name_or_path: str) -> str:
    """Resolve an existing palette file path, or a bundled palette by stem/filename.

    Bundled palettes live in `mode8/palettes/` (the legacy `artkit/palettes/` folder is searched second while it
    still exists). An unknown palette is an :class:`~mode8.errors.InputError` (a ``ValueError``; CLI exit 2,
    Studio 400).
    """
    if os.path.isfile(name_or_path):
        return name_or_path
    base = os.path.basename(name_or_path)
    stem = base.rsplit(".", 1)[0] if "." in base else base
    pkg = os.path.dirname(os.path.abspath(__file__))
    dirs = [os.path.join(pkg, "palettes"), os.path.join(os.path.dirname(pkg), "artkit", "palettes")]
    for d in dirs:
        for cand in (base, stem + ".gpl"):
            p = os.path.join(d, cand)
            if os.path.isfile(p):
                return p
    avail = sorted(
        {f[:-4] for d in dirs if os.path.isdir(d) for f in os.listdir(d) if f.endswith(".gpl")}
    )
    raise InputError(
        f"palette {name_or_path!r} not found as a file or bundled palette; available: {', '.join(avail) or 'none'}",
        param="palette",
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
                             f"{type(palette).__name__}", param="palette") from None
    if rows and all(isinstance(v, (int, np.integer)) and not isinstance(v, bool) for v in rows):
        if len(rows) % 3:
            raise InputError("a flat palette color list needs a multiple of 3 values (r, g, b, ...)", param="palette")
        rows = [rows[i:i + 3] for i in range(0, len(rows), 3)]
    cols: list[tuple[int, int, int]] = []
    for row in rows:
        if isinstance(row, str):
            m = _HEX_COLOR_RE.fullmatch(row.strip())
            if not m:
                raise InputError(f"invalid palette color {row[:40]!r}: use '#rrggbb' or [r, g, b]", param="palette")
            h = m.group(1)
            cols.append((int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)))
            continue
        try:
            vals = [v for v in row]
        except TypeError:
            raise InputError(f"invalid palette color {row!r}: use '#rrggbb' or [r, g, b]", param="palette") from None
        if len(vals) not in (3, 4) or not all(
                isinstance(v, (int, np.integer)) and not isinstance(v, bool) and 0 <= int(v) <= 255
                for v in vals[:3]):
            raise InputError(f"invalid palette color {vals!r}: use '#rrggbb' or [r, g, b] with 0..255 integers", param="palette")
        cols.append((int(vals[0]), int(vals[1]), int(vals[2])))
    if not cols:
        raise InputError("palette has no colors", param="palette")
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
    ``bg="transparent"`` (T1-5, BC: was ``"corners"``) keys the flat background flooded from the corners; with
    `despill=True` the median opaque corner color serves as that key.
    """
    if bg not in (None, "transparent"):
        hint = ' (renamed: use bg="transparent")' if bg == "corners" else ""
        raise InputError(f"bg must be 'transparent' or omitted, got {bg!r}{hint}", param="bg")
    palette = palette_colors(palette)
    if metric not in METRICS:
        raise InputError(f"unknown metric {metric!r}; expected one of {METRICS}", param="metric")
    if dither not in DITHERS:
        raise InputError(f"unknown dither {dither!r}; expected one of {DITHERS}", param="dither")
    size = check_size(size)
    if colors is not None and int(colors) < 1:
        raise InputError(f"colors must be >= 1, got {colors}", param="colors")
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
    elif bg == "transparent":
        bg_key = _corner_key(out, out_a)
        out_a = corner_alpha(out, out_a)
        if despill and bg_key is not None:
            # The flooded corner color is the chroma key here: despill its blended edge fringe too.
            out, out_a = despill_edges(out, out_a, bg_key)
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
    despill: bool = True,
) -> dict:
    """Downsample, key background BEFORE palette quantization, and save crisp binary-alpha PNG.

    When a background is keyed (`key_color`, or ``bg="transparent"``) `despill` (default on, as in
    ``mode8 gen``) strips the key-blended silhouette fringe before palette snapping.
    """
    from .errors import require_file

    with Image.open(require_file(source, "image")) as im:
        res, core = pixelize_image(
            im, size=size, block=block, palette=palette, colors=colors, key_color=key_color, key_tol=key_tol,
            bg=bg, metric=metric, dither=dither, despill=bool(despill)
        )
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    res.save(dst)
    info: dict = {"out": dst, **core, "despill": bool(despill)}
    if preview > 1:
        pv = dst.rsplit(".", 1)[0] + f"_x{preview}.png"
        res.resize((res.width * preview, res.height * preview), Image.NEAREST).save(pv)
        info["preview"] = pv
    return info


# ===========================================================================
# Grid-aware render pixelization (round 1 quality push, BC2 / BC4)
#
# A diffusion render of pixel art already *has* a pixel grid (the model's native block, 3 to 7 px per art
# pixel on the bundled models). The fixed-grid path above divides the render into `size` cells, which
# ignores that grid: a 28:1 reduction of finished art, or an upsample of coarser art (uneven pixels).
# The functions below detect the render's own grid, resample on it, key the background by its measured
# color, quantize in OKLab, and only then reduce to the target with a line-preserving reducer.
# ===========================================================================

GRID_MIN_SCORE = 0.09  # run-length grid score below which a render has "no reliable grid"
GRID_MIN_BLOCK = 2.0
GRID_MAX_BLOCK = 40.0
LINE_MIN_CONTRAST = 0.16  # OKLab L a kept line color must sit below the cell's majority color
LINE_MAX_L = 0.42  # only colors this dark count as line ("ink") colors
ALPHA_KEEP = 0.45  # share of a reduced cell that must be opaque for the output pixel to be opaque

_LMS_INV = np.linalg.inv(_LMS)
_LAB_INV = np.linalg.inv(_LAB)


def oklab_to_srgb(lab: np.ndarray) -> np.ndarray:
    """Convert (..., 3) OKLab values back to float sRGB in 0..255 (clipped)."""
    lms = np.asarray(lab, dtype=float) @ _LAB_INV.T
    lin = (lms ** 3) @ _LMS_INV.T
    lin = np.clip(lin, 0.0, 1.0)
    c = np.where(lin <= 0.0031308, 12.92 * lin, 1.055 * np.power(lin, 1 / 2.4) - 0.055)
    return np.clip(c * 255.0, 0.0, 255.0)


def _to_u8(rgb_float: np.ndarray) -> np.ndarray:
    return np.clip(np.rint(rgb_float), 0, 255).astype(np.uint8)


def label_components(mask: np.ndarray, connectivity: int = 4) -> tuple[np.ndarray, int]:
    """Label the connected ``True`` regions of a 2-D mask (run-based union-find, fast on large masks).

    Returns ``(labels, count)``: an int32 array with 0 for background and 1..count for components.
    """
    mask = np.asarray(mask, dtype=bool)
    h, w = mask.shape
    labels = np.zeros((h, w), dtype=np.int32)
    if not mask.any():
        return labels, 0
    ext = 1 if connectivity == 8 else 0
    parent: list[int] = [0]

    def find(a: int) -> int:
        root = a
        while parent[root] != root:
            root = parent[root]
        while parent[a] != root:
            parent[a], a = root, parent[a]
        return root

    rows: list[list[tuple[int, int, int]]] = []
    prev: list[tuple[int, int, int]] = []
    m8 = mask.astype(np.int8)
    zero = np.zeros(1, dtype=np.int8)
    for y in range(h):
        d = np.diff(np.concatenate((zero, m8[y], zero)))
        starts = np.flatnonzero(d == 1).tolist()
        ends = np.flatnonzero(d == -1).tolist()
        cur: list[tuple[int, int, int]] = []
        j = 0
        for s, e in zip(starts, ends):
            while j < len(prev) and prev[j][1] + ext <= s:
                j += 1
            lab = 0
            k = j
            while k < len(prev) and prev[k][0] < e + ext:
                pl = find(prev[k][2])
                if lab == 0:
                    lab = pl
                elif pl != lab:
                    a, b = (lab, pl) if lab < pl else (pl, lab)
                    parent[b] = a
                    lab = a
                k += 1
            if lab == 0:
                lab = len(parent)
                parent.append(lab)
            cur.append((s, e, lab))
        rows.append(cur)
        prev = cur
    final = np.zeros(len(parent), dtype=np.int32)
    nxt = 0
    for i in range(1, len(parent)):
        r = find(i)
        if r == i:
            nxt += 1
            final[i] = nxt
    for i in range(1, len(parent)):
        final[i] = final[find(i)]
    for y, cur in enumerate(rows):
        for s, e, lab in cur:
            labels[y, s:e] = final[lab]
    return labels, nxt


# --------------------------------------------------------------------------- grid detection

def _run_hist(rgb: np.ndarray, tol: int = 24, maxrun: int = 64, stride: int = 3) -> np.ndarray:
    """Histogram of horizontal and vertical run lengths between strong color changes.

    Soft edges (1 px anti-aliasing ramps) are merged into one edge, so a run is the distance between two
    art-pixel boundaries."""
    arr = np.asarray(rgb, dtype=np.int16)
    hist = np.zeros(maxrun + 1)
    for a in (arr, arr.transpose(1, 0, 2)):
        if a.shape[1] < 3:
            continue
        d = np.abs(np.diff(a, axis=1)).max(axis=2) > tol
        for row in d[::stride]:
            pos = np.flatnonzero(row)
            if len(pos) < 2:
                continue
            keep = pos[np.append(np.diff(pos) > 1, True)]
            r = np.diff(keep)
            r = r[r <= maxrun]
            if len(r):
                hist += np.bincount(r, minlength=maxrun + 1)[: maxrun + 1]
    return hist


def detect_grid(rgb: np.ndarray, min_score: float = GRID_MIN_SCORE) -> dict:
    """Detect the native pixel block of a render (pixel art drawn by a diffusion model, or an upscale).

    The run lengths between strong color changes cluster on multiples of the art's pixel size. Every
    period ``p`` in 2..40 px (0.1 steps) is scored by the share of runs within ``max(0.75, 0.12 p)`` of a
    multiple of ``p``, minus the share random runs would reach; the best period wins. Returns
    ``{"block", "score", "reliable"}``; ``reliable`` is false for painterly renders with no consistent
    grid (they take the area-reduce path) and for blocks under 2 px.
    """
    rgb = np.asarray(rgb)[..., :3]
    h, w = rgb.shape[:2]
    hi = min(GRID_MAX_BLOCK, max(GRID_MIN_BLOCK, min(h, w) / 6.0))
    hist = _run_hist(rgb)
    tot = hist.sum()
    if tot < 20:
        return {"block": 1.0, "score": 0.0, "reliable": False}
    r = np.arange(len(hist), dtype=float)
    scores: list[tuple[float, float]] = []
    for p10 in range(int(GRID_MIN_BLOCK * 10), int(hi * 10) + 1):
        p = p10 / 10.0
        tolp = max(0.75, 0.12 * p)
        m = np.abs(r / p - np.round(r / p)) * p
        ok = (m <= tolp) & (r >= p * 0.8)
        share = hist[ok].sum() / tot
        expect = min(1.0, 2.0 * tolp / p)
        scores.append((p, share - expect))
    sd = {round(p, 1): s for p, s in scores}
    best_p, best_s = max(scores, key=lambda t: (t[1], -t[0]))
    # Half a block explains every run a block explains (14, 28, 42 are multiples of 7 too), so the best
    # period can be a sub-harmonic. Promote it to an integer multiple that scores as well; a true 7 px grid
    # has odd multiples of 7 that 14 cannot explain, so its multiple scores clearly lower.
    for mult in (4, 3, 2):
        q = round(best_p * mult, 1)
        cand = [(round(q + d, 1), sd.get(round(q + d, 1), -1.0)) for d in (-0.1, 0.0, 0.1)]
        cp, cs = max(cand, key=lambda t: t[1])
        if cs >= best_s - 0.02:
            best_p, best_s = cp, cs
            break
    reliable = bool(best_s >= min_score and best_p >= GRID_MIN_BLOCK)
    if reliable:
        # Run tolerances bias the estimate by a few percent: harmless on a jittery model grid, but on an
        # exact upscale it drifts by a whole art pixel over 70 cells. Keep whichever period reconstructs
        # the render better: the run-length estimate or the edge-aligned refinement.
        fine = _refine_period(rgb, best_p)
        if abs(fine - best_p) >= 0.02 and (
                best_s >= 0.45 or _recon_error(rgb, fine) < _recon_error(rgb, best_p) * 0.95):
            best_p = fine
        # an upscale by an integer factor (a draft the model copied, a preview) is exactly that factor
        k = float(round(best_p))
        if k != best_p and abs(best_p - k) <= 0.05 and _recon_error(rgb, k) <= _recon_error(rgb, best_p) + 1e-9:
            best_p = k
    return {"block": float(round(best_p, 2)), "score": round(float(best_s), 4), "reliable": reliable}


def _recon_error(rgb: np.ndarray, block: float) -> float:
    """Mean OKLab error of rebuilding `rgb` from one color per grid cell (lower = the grid fits)."""
    xs, ys = grid_lines(rgb, block, 1), grid_lines(rgb, block, 0)
    nat, _ = resample_grid(rgb, None, xs, ys)
    ex = np.clip(np.searchsorted(xs, np.arange(rgb.shape[1]), side="right") - 1, 0, len(xs) - 2)
    ey = np.clip(np.searchsorted(ys, np.arange(rgb.shape[0]), side="right") - 1, 0, len(ys) - 2)
    up = nat[ey[:, None], ex[None, :]].astype(float)
    return float(np.abs(up - np.asarray(rgb, dtype=float)[..., :3]).mean())


def _refine_period(rgb: np.ndarray, p0: float, span: float = 0.3, step: float = 0.02) -> float:
    """Fine-tune a run-length period estimate on the edge profiles: the period (and best phase) whose
    predicted boundaries land on the most strong edges. Run tolerances bias the coarse estimate by a few
    percent; over 70 cells that would drift by a whole art pixel."""
    profs = [_edge_profile(rgb, 1), _edge_profile(rgb, 0)]
    best_p, best_v = p0, -1.0
    for p in np.arange(max(GRID_MIN_BLOCK, p0 - span), p0 + span + 1e-9, step):
        v = 0.0
        for e in profs:
            n = len(e)
            if n < 2 * p:
                continue
            ks = np.arange(0.0, n, p)
            bestph = 0.0
            for ph in np.arange(0.0, p, 0.5):
                idx = np.round(ks + ph).astype(int)
                idx = idx[idx < n]
                bestph = max(bestph, float(e[idx].mean()))
            v += bestph
        if v > best_v + 1e-9:
            best_p, best_v = float(p), v
    return best_p


def estimate_block(rgb: np.ndarray) -> float:
    """Native pixel block size of a render (:func:`detect_grid`); 1.0 when it has no reliable grid."""
    g = detect_grid(rgb)
    return g["block"] if g["reliable"] else 1.0


def _edge_profile(rgb: np.ndarray, axis: int, tol: int = 24) -> np.ndarray:
    """Per boundary between column (axis=1) or row (axis=0) i and i+1: how many lines cross a strong edge."""
    a = np.asarray(rgb, dtype=np.int16)
    d = np.abs(np.diff(a, axis=axis)).max(axis=2) > tol
    return d.sum(axis=0 if axis == 1 else 1).astype(float)


def grid_lines(rgb: np.ndarray, block: float, axis: int) -> np.ndarray:
    """Cell boundaries ``0 = b0 < b1 < ... = n`` of a native grid of period `block` along `axis`.

    A global phase is fitted to the edge profile, then every predicted boundary snaps to the strongest
    edge within a quarter block (the models' grids jitter by a pixel). Partial cells under half a block at
    either end are dropped (their pixels belong to no art pixel)."""
    n = rgb.shape[1 if axis == 1 else 0]
    e = _edge_profile(rgb, axis)
    p = float(block)
    if n < 2 or p < 1.5 or not len(e):
        return np.arange(n + 1)
    best_ph, best_s = 0.0, -1.0
    for ph in np.arange(0.0, p, 0.25):
        idx = np.round(np.arange(ph, n - 1, p)).astype(int)
        idx = idx[(idx >= 0) & (idx < len(e))]
        if not len(idx):
            continue
        s = e[idx].mean()
        if s > best_s:
            best_ph, best_s = float(ph), s
    pred = np.round(np.arange(best_ph, n - 1, p)).astype(int)
    pred = pred[(pred >= 0) & (pred < len(e))]
    rad = max(1, int(round(p * 0.25)))
    floor = e.mean() * 1.5
    bounds: list[int] = [0]
    min_gap = max(1, int(p * 0.5))
    for i in pred.tolist():
        lo, hi = max(0, i - rad), min(len(e), i + rad + 1)
        win = e[lo:hi]
        j = lo + int(win.argmax()) if win.max() > floor else i
        b = j + 1
        if b - bounds[-1] >= min_gap and n - b >= 1:
            bounds.append(b)
    bounds.append(n)
    out = np.array(bounds)
    # drop slivers at the ends
    if len(out) > 2 and out[1] - out[0] < p * 0.5:
        out = out[1:]
    if len(out) > 2 and out[-1] - out[-2] < p * 0.5:
        out = out[:-1]
    return out


def _cell_index(bounds: np.ndarray, inner: float) -> tuple[np.ndarray, np.ndarray]:
    """Index matrix (cells, k) of the inner part of each cell plus its validity mask."""
    starts, ends = bounds[:-1], bounds[1:]
    size = ends - starts
    trim = np.floor(size * inner).astype(int)
    a = starts + trim
    b = np.maximum(a + 1, ends - trim)
    k = int((b - a).max())
    idx = a[:, None] + np.arange(k)[None, :]
    valid = idx < b[:, None]
    return np.minimum(idx, (b - 1)[:, None]), valid


def resample_grid(
    rgb: np.ndarray, alpha: np.ndarray | None, xs: np.ndarray, ys: np.ndarray, inner: float = 0.25
) -> tuple[np.ndarray, np.ndarray]:
    """One color per native cell: the median of the cell's inner half (edges and anti-aliasing excluded).

    `xs` / `ys` are cell boundaries (:func:`grid_lines`). Alpha is the inner-half opaque majority."""
    rgb = np.asarray(rgb)
    ix, vx = _cell_index(np.asarray(xs), inner)
    iy, vy = _cell_index(np.asarray(ys), inner)
    block = rgb[iy[:, None, :, None], ix[None, :, None, :]].astype(float)  # (nh, nw, ky, kx, 3)
    valid = vy[:, None, :, None] & vx[None, :, None, :]
    nh, nw, ky, kx = valid.shape
    flat = block.reshape(nh, nw, ky * kx, 3)
    vflat = valid.reshape(nh, nw, ky * kx)
    flat[~vflat] = np.nan
    with np.errstate(all="ignore"):
        med = np.nanmedian(flat, axis=2)
    out = _to_u8(med)
    if alpha is None:
        return out, np.full((nh, nw), 255, dtype=np.uint8)
    ab = (np.asarray(alpha)[iy[:, None, :, None], ix[None, :, None, :]] >= 128).reshape(nh, nw, ky * kx)
    frac = (ab & vflat).sum(axis=2) / np.maximum(1, vflat.sum(axis=2))
    return out, np.where(frac >= 0.5, 255, 0).astype(np.uint8)


# --------------------------------------------------------------------------- background, frame, shadow

def measure_background(rgb: np.ndarray, ring: int | None = None, *, exclude_bottom: bool = False) -> dict:
    """The render's real background: the median color of its border ring and how uniform that ring is.

    Returns ``{"rgb", "spread", "uniform"}``; ``spread`` is the 90th percentile OKLab distance of ring
    pixels from the median (a flat key re-rendered by a model has a spread around 0.01 to 0.04).
    With ``exclude_bottom=True`` the bottom strip is omitted so bottom-cropped subjects (such as
    half-body ``vn_bust`` sprites) do not break background measurement."""
    rgb = np.asarray(rgb)[..., :3]
    h, w = rgb.shape[:2]
    t = ring or max(2, int(round(min(h, w) * 0.015)))
    parts = [rgb[:t].reshape(-1, 3), rgb[:, :t].reshape(-1, 3), rgb[:, -t:].reshape(-1, 3)]
    if not exclude_bottom:
        parts.append(rgb[-t:].reshape(-1, 3))
    px = np.concatenate(parts).astype(float)
    lab = srgb_to_oklab(px)
    med_lab = np.median(lab, axis=0)
    d = np.sqrt(((lab - med_lab) ** 2).sum(axis=1))
    # median of the pixels closest to the median (robust to a subject touching the border)
    core = px[d <= np.percentile(d, 60)]
    med = np.median(core, axis=0)
    spread = float(np.percentile(d, 90))
    return {"rgb": tuple(int(round(v)) for v in med), "spread": round(spread, 4), "uniform": spread < 0.08}


def background_distance(rgb: np.ndarray, bg_rgb) -> np.ndarray:
    """OKLab distance of every pixel to the background color."""
    lab = srgb_to_oklab(np.asarray(rgb, dtype=float)[..., :3])
    return np.sqrt(((lab - srgb_to_oklab(np.asarray(bg_rgb, dtype=float))) ** 2).sum(axis=-1))


def _is_neutral(rgb, max_chroma: float = 0.04) -> bool:
    lab = srgb_to_oklab(np.asarray(rgb, dtype=float)[:3])
    return float(np.hypot(lab[1], lab[2])) < max_chroma


def key_mask(dist: np.ndarray, tol: float, enclosed_tol: float | None = None, min_enclosed: int = 2) -> np.ndarray:
    """Background mask from a background-distance map.

    Pixels within `tol` that connect to the image border are background; enclosed regions (the gap
    between two legs, the inside of a handle) are background too when they sit within `enclosed_tol`
    of the background color and cover at least `min_enclosed` pixels (a negative `enclosed_tol` keys none)."""
    cand = dist <= tol
    labels, n = label_components(cand, 4)
    if n == 0:
        return cand
    border = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    bg = np.isin(labels, border[border > 0])
    et = tol * 0.7 if enclosed_tol is None else enclosed_tol
    inner = cand & ~bg
    if inner.any():
        counts = np.bincount(labels[inner], minlength=n + 1)
        sums = np.bincount(labels[inner], weights=dist[inner], minlength=n + 1)
        means = sums / np.maximum(1, counts)
        okl = np.flatnonzero((counts >= min_enclosed) & (means <= et))
        okl = okl[okl > 0]
        if len(okl):
            bg |= np.isin(labels, okl)
    return bg


KEY_HUE_TOL = 25.0  # T1-2: degrees of OKLab hue around the key that count as "key-hued"
KEY_HUE_MIN_CHROMA = 0.35  # ... at this share of the key's own chroma or more
KEY_HUE_DARK_L = 0.3  # neighbours this dark (outlines) never vouch for a pixel's hue


def _hue_chroma(lab: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    return np.degrees(np.arctan2(lab[..., 2], lab[..., 1])) % 360.0, np.hypot(lab[..., 1], lab[..., 2])


def key_hue_fringe(lab: np.ndarray, opaque: np.ndarray, key_rgb, hue_tol: float = KEY_HUE_TOL,
                   min_chroma: float = KEY_HUE_MIN_CHROMA) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Key-colored pixels left in the subject (T1-2): blends of the background into an edge, and gaps.

    A pixel is *key-hued* when its OKLab hue is within `hue_tol` degrees of the key's and its chroma is at
    least `min_chroma` of the key's chroma (a gray key has no hue: nothing is key-hued). It is *fringe* when
    one of its 8 neighbours is opaque, not key-hued and not dark, and that neighbour is either a different hue
    (more than `hue_tol` away) or clearly less saturated: a mix of the subject and the key sits between them,
    while a purple cloak (a subject that is key-hued itself) is surrounded by its own key-hued pixels and its
    dark outline, which vouch for nothing. Returns ``(fringe, key_hued, ref_lab)`` where ``ref_lab`` holds, for
    fringe pixels, the mean OKLab of the neighbours that exposed them (the color to repaint with)."""
    lab = np.asarray(lab, dtype=float)
    h, w = opaque.shape
    klab = srgb_to_oklab(np.asarray(key_rgb, dtype=float)[:3])
    kh, kc = _hue_chroma(klab)
    hue, chroma = _hue_chroma(lab)
    none = np.zeros((h, w), dtype=bool)
    if kc < 0.06:
        return none, none, np.zeros_like(lab)
    dh = np.abs((hue - kh + 180.0) % 360.0 - 180.0)
    keyed = opaque & (dh <= hue_tol) & (chroma >= min_chroma * kc)
    if not keyed.any():
        return none, keyed, np.zeros_like(lab)
    voucher = opaque & ~keyed & (lab[..., 0] > KEY_HUE_DARK_L)
    fringe = np.zeros((h, w), dtype=bool)
    acc = np.zeros_like(lab)
    cnt = np.zeros((h, w))
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dy == 0 and dx == 0:
                continue
            nv = _shift(voucher, dy, dx, False)
            nl = _shift(lab, dy, dx, 0.0)
            nh, nc = _hue_chroma(nl)
            other = np.abs((nh - hue + 180.0) % 360.0 - 180.0) > hue_tol
            weaker = nc + 0.03 < chroma
            hit = keyed & nv & (other | weaker)
            fringe |= hit
            acc[hit] += nl[hit]
            cnt[hit] += 1
    ref = np.where(cnt[..., None] > 0, acc / np.maximum(cnt, 1)[..., None], 0.0)
    return fringe, keyed, ref


def remove_key_fringe(rgb: np.ndarray, alpha: np.ndarray, key_rgb, passes: int = 4,
                      snap: bool = False) -> tuple[np.ndarray, np.ndarray, int]:
    """Drop key-hued fringe on the silhouette edge and repaint key-hued pixels inside it (T1-2).

    Fringe pixels (:func:`key_hue_fringe`) that touch transparency become transparent; enclosed fringe takes
    the color of the neighbours that exposed it (with `snap`, the nearest of those neighbours' own colors, so no
    new color appears: used on finished pixel art). A connected key-hued gap with no subject inside (the hole of
    a key's bow, the space between two legs) that is close to the key goes transparent whole. Repeats while
    fringe remains (a blended edge is a few pixels thick). Returns ``(rgb, alpha, changed_pixels)``."""
    rgb = np.array(rgb, dtype=np.uint8, copy=True)
    alpha = np.array(alpha, dtype=np.uint8, copy=True)
    klab = srgb_to_oklab(np.asarray(key_rgb, dtype=float)[:3])
    changed = 0
    op = alpha >= 128
    lab = srgb_to_oklab(rgb.astype(float))
    _, keyed, _ = key_hue_fringe(lab, op, key_rgb)
    if keyed.any():
        # whole key-hued gaps that are near the key color: background seen through the subject
        labels, n = label_components(keyed, 4)
        if n:
            d = np.sqrt(((lab - klab) ** 2).sum(axis=-1))
            sums = np.bincount(labels.ravel(), weights=d.ravel(), minlength=n + 1)
            cnts = np.bincount(labels.ravel(), minlength=n + 1)
            means = sums / np.maximum(1, cnts)
            # ... and specks of key hue (1 to 3 px) on the silhouette edge with no subject color beside them
            edge_l = np.bincount(labels.ravel(), weights=(_neighbors_any(~op) & keyed).ravel(), minlength=n + 1)
            gap = np.flatnonzero(((means <= 0.16) | ((cnts <= 3) & (edge_l > 0))) & (cnts > 0))
            gap = gap[gap > 0]
            if len(gap):
                m = np.isin(labels, gap)
                alpha[m] = 0
                rgb[m] = 0
                changed += int(m.sum())
    for _ in range(passes):
        op = alpha >= 128
        lab = srgb_to_oklab(rgb.astype(float))
        fringe, keyed, ref = key_hue_fringe(lab, op, key_rgb)
        if not fringe.any():
            break
        edge = fringe & _neighbors_any(~op)
        inner = fringe & ~edge
        if inner.any():
            if snap:
                # take an existing neighbour color (keeps a locked palette): the voucher closest to the blend
                voucher = op & ~keyed & (lab[..., 0] > KEY_HUE_DARK_L)
                h, w = op.shape
                new_rgb = rgb.copy()
                for y, x in zip(*np.nonzero(inner)):
                    best, bd = None, np.inf
                    for dy in (-1, 0, 1):
                        for dx in (-1, 0, 1):
                            yy, xx = y + dy, x + dx
                            if (dy or dx) and 0 <= yy < h and 0 <= xx < w and voucher[yy, xx]:
                                d = float(((lab[yy, xx] - ref[y, x]) ** 2).sum())
                                if d < bd:
                                    best, bd = rgb[yy, xx], d
                    if best is not None:
                        new_rgb[y, x] = best
                rgb = new_rgb
            else:
                rgb[inner] = _to_u8(oklab_to_srgb(ref[inner]))
        alpha[edge] = 0
        rgb[edge] = 0
        changed += int(fringe.sum())
    return rgb, alpha, changed


def _neighbors_any(mask: np.ndarray) -> np.ndarray:
    """True where a 4-neighbour is set (outside the image counts as set: the canvas edge is transparent)."""
    p = np.pad(mask, 1, constant_values=True)
    return p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]


def detect_frame(rgb: np.ndarray, max_frac: float = 0.08, uniform: float = 0.85, contrast: float = 0.08) -> dict:
    """Find a uniform border or frame drawn around an opaque render and the box inside it.

    A side has a frame when its outermost lines are each near-uniform (`uniform` share within 0.06 OKLab
    of the line median) and the first non-uniform line inside differs from them by `contrast`. Returns
    ``{"sides": [...], "box": (x0, y0, x1, y1)}`` (box is the whole image when no side has a frame)."""
    rgb = np.asarray(rgb)[..., :3]
    h, w = rgb.shape[:2]
    lab = srgb_to_oklab(rgb.astype(float))

    def line(side: str, i: int) -> np.ndarray:
        return {"top": lab[i], "bottom": lab[h - 1 - i], "left": lab[:, i], "right": lab[:, w - 1 - i]}[side]

    box = [0, 0, w, h]
    sides: list[str] = []
    for side in ("top", "bottom", "left", "right"):
        n = h if side in ("top", "bottom") else w
        lim = max(1, int(n * max_frac))
        depth = 0
        med_first = None
        while depth < lim:
            ln = line(side, depth)
            med = np.median(ln, axis=0)
            frac = (np.sqrt(((ln - med) ** 2).sum(axis=1)) <= 0.06).mean()
            if frac < uniform:
                break
            if med_first is None:
                med_first = med
            elif np.sqrt(((med - med_first) ** 2).sum()) > 0.06 and depth >= 1:
                break
            depth += 1
        if depth == 0 or depth >= lim or med_first is None:
            continue
        inner = line(side, depth)
        d_in = np.sqrt(((inner - med_first) ** 2).sum(axis=1))
        # the line inside must be content (mostly unlike the frame), not more of the same background
        if (d_in > contrast).mean() < 0.5:
            continue
        sides.append(side)
        if side == "top":
            box[1] = depth
        elif side == "bottom":
            box[3] = h - depth
        elif side == "left":
            box[0] = depth
        else:
            box[2] = w - depth
    # a frame is drawn on at least two sides; a single uniform edge is usually sky or floor
    if len(sides) < 2:
        return {"sides": [], "box": (0, 0, w, h)}
    return {"sides": sides, "box": tuple(int(v) for v in box)}


def _bottom_bar(opaque, shade, cand, y0, y1, x0, x1, sh, min_share) -> np.ndarray:
    """Per-column bar test of :func:`ground_shadow_mask`: thin runs of `shade` at the subject's bottom with
    background above, spanning at least `min_share` of the subject's base."""
    out = np.zeros(opaque.shape, dtype=bool)
    band_lim = max(2, int(round(0.12 * sh)))
    tops: dict[int, int] = {}
    for x in range(x0, x1):
        col = opaque[y0:y1, x]
        if not col.any():
            continue
        yb = y0 + int(np.flatnonzero(col).max())
        if yb < y1 - 1 - max(1, int(0.06 * sh)) or not shade[yb, x]:
            continue
        y = yb
        while y >= y0 and shade[y, x] and yb - y < band_lim + 1:
            y -= 1
        run = yb - y
        if run <= band_lim and (y < y0 or not opaque[y, x]) and cand[y + 1:yb + 1, x].any():
            tops[x] = y + 1
    # compare with the subject's base (the columns its bottom 15% occupies), not its widest part
    base = opaque[y1 - max(2, int(0.15 * sh)):y1, x0:x1].any(axis=0).sum()
    if len(tops) < max(3, min_share * base):
        return out
    for x, top in tops.items():
        out[top:y1, x] = shade[top:y1, x]
    band_top = int(np.median(list(tops.values())))
    rows = slice(band_top, y1)
    under = shade[rows, x0:x1].copy()
    # only the band rows under the feet that continue the band sideways
    out[rows, x0:x1] |= under & _horizontal_reach(out[rows, x0:x1] | under, out[rows, x0:x1])
    return out


def ground_shadow_mask(rgb: np.ndarray, opaque: np.ndarray, bg_rgb) -> np.ndarray:
    """Pixels of a baked ground or cast shadow: a darker shade of the background painted around the subject.

    Shade pixels lie near the OKLab segment from black to the background color and are darker than it. Three
    tests, any of which marks a shadow:

    * a bar under the feet: per column, the shade run at the subject's bottom is thin (at most 12% of the
      subject height) with background above it, over at least an eighth of the subject's base (a quarter
      of it when the shade is near-black, so a dark boot toe is never mistaken for a shadow);
    * a cast shadow beside the subject (isometric props): a flat connected region of a colored shade of the
      background (a soft gradient is fine) in the lower 60% of the subject, a quarter or more of whose outline
      touches the background.
    """
    out = np.zeros(opaque.shape, dtype=bool)
    ys, xs = np.nonzero(opaque)
    if len(ys) < 16:
        return out
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    sh = y1 - y0
    lab = srgb_to_oklab(np.asarray(rgb, dtype=float)[..., :3])
    bg = srgb_to_oklab(np.asarray(bg_rgb, dtype=float))
    bb = float((bg ** 2).sum())
    t = (lab * bg).sum(axis=-1) / max(bb, 1e-9)
    dline = np.sqrt(((lab - t[..., None] * bg) ** 2).sum(axis=-1))
    darker = lab[..., 0] < bg[0] - 0.04
    # colored shade (soft edges included) and its clearly darker core
    shade = opaque & (dline < 0.06) & (t > 0.15) & (t < 1.1)
    out |= _bottom_bar(opaque, shade, shade & darker, y0, y1, x0, x1, sh, 0.12)
    # near-black shade: the same bar test, stricter about width
    dark_shade = opaque & (dline < 0.06) & (t >= -0.05) & (t < 1.1)
    out |= _bottom_bar(opaque, dark_shade, dark_shade & darker, y0, y1, x0, x1, sh, 0.25)
    # cast shadows beside the subject
    core = shade & darker
    core[: y0 + int(sh * 0.4)] = False
    if core.any():
        labels, n = label_components(core, 8)
        bgn = ~opaque
        p = np.pad(bgn, 1, constant_values=True)
        touch_bg = p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]
        cnt = np.bincount(labels.ravel(), minlength=n + 1)
        min_area = max(6, int(0.004 * opaque.sum()))
        for i in np.flatnonzero(cnt >= min_area):
            if i == 0:
                continue
            m = labels == i
            pe = m & ~(np.pad(m, 1)[:-2, 1:-1] & np.pad(m, 1)[2:, 1:-1] & np.pad(m, 1)[1:-1, :-2] & np.pad(m, 1)[1:-1, 2:])
            if pe.sum() and (pe & touch_bg).sum() / pe.sum() >= 0.25 and float(lab[m][:, 0].std()) < 0.1:
                # take the soft edge with it
                grow = m.copy()
                for _ in range(2):
                    g2 = grow.copy()
                    g2[1:] |= grow[:-1]
                    g2[:-1] |= grow[1:]
                    g2[:, 1:] |= grow[:, :-1]
                    g2[:, :-1] |= grow[:, 1:]
                    grow = g2 & shade
                out |= grow | m
    return out


def _horizontal_reach(allowed: np.ndarray, seed: np.ndarray) -> np.ndarray:
    """Pixels of `allowed` reachable from `seed` along their row."""
    reach = seed & allowed
    for _ in range(allowed.shape[1]):
        grow = reach.copy()
        grow[:, 1:] |= reach[:, :-1]
        grow[:, :-1] |= reach[:, 1:]
        grow &= allowed
        if np.array_equal(grow, reach):
            break
        reach = grow
    return reach


# --------------------------------------------------------------------------- OKLab quantization

def oklab_kmeans(
    lab: np.ndarray, k: int, weights: np.ndarray | None = None, iters: int = 24, protect: bool = True
) -> np.ndarray:
    """Deterministic weighted k-means in OKLab (k-means++ seeding with a fixed RNG).

    With `protect` the darkest and lightest clusters are pinned to the 2nd / 98th lightness percentile
    colors, so outlines stay ink-dark and highlights stay bright instead of being averaged toward the
    middle. Returns ``(m, 3)`` OKLab centroids, ``m <= k``."""
    lab = np.asarray(lab, dtype=float).reshape(-1, 3)
    if weights is None:
        weights = np.ones(len(lab))
    weights = np.asarray(weights, dtype=float)
    k = max(1, min(int(k), len(lab)))
    rng = np.random.default_rng(0)
    # k-means++ seeding (weighted)
    first = int(np.argmin(lab[:, 0]))
    cent = [lab[first]]
    d2 = ((lab - cent[0]) ** 2).sum(axis=1)
    for _ in range(1, k):
        p = d2 * weights
        if p.sum() <= 0:
            break
        i = int(rng.choice(len(lab), p=p / p.sum()))
        cent.append(lab[i])
        d2 = np.minimum(d2, ((lab - lab[i]) ** 2).sum(axis=1))
    c = np.array(cent)
    for _ in range(iters):
        d = ((lab[:, None, :] - c[None]) ** 2).sum(axis=2)
        a = d.argmin(axis=1)
        newc = c.copy()
        for j in range(len(c)):
            m = a == j
            if m.any():
                newc[j] = np.average(lab[m], axis=0, weights=weights[m])
        if np.allclose(newc, c, atol=1e-5):
            c = newc
            break
        c = newc
    # drop empty clusters
    d = ((lab[:, None, :] - c[None]) ** 2).sum(axis=2)
    a = d.argmin(axis=1)
    used = np.unique(a)
    c = c[used]
    if protect and len(c) >= 3:
        order = np.argsort(lab[:, 0])
        cw = np.cumsum(weights[order]) / weights.sum()
        dark = lab[order[min(len(order) - 1, int(np.searchsorted(cw, 0.02)))]]
        light = lab[order[min(len(order) - 1, int(np.searchsorted(cw, 0.98)))]]
        jd, jl = int(np.argmin(c[:, 0])), int(np.argmax(c[:, 0]))
        if jd != jl:
            if dark[0] < c[jd, 0]:
                c[jd] = dark
            if light[0] > c[jl, 0]:
                c[jl] = light
    return c


def _unique_weighted(rgb_u8: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Unique colors of an (N, 3) uint8 array: (colors, counts, inverse index)."""
    packed = (rgb_u8[:, 0].astype(np.int64) << 16) | (rgb_u8[:, 1].astype(np.int64) << 8) | rgb_u8[:, 2]
    u, inv, cnt = np.unique(packed, return_inverse=True, return_counts=True)
    cols = np.stack([(u >> 16) & 255, (u >> 8) & 255, u & 255], axis=1).astype(np.uint8)
    return cols, cnt, inv


PAL_NEUTRAL_C = 0.045  # OKLab chroma under which a palette color (or a cluster) is a neutral grey


def map_clusters_to_palette(
    cent_lab: np.ndarray, weights: np.ndarray, pal_rgb: np.ndarray, metric: str = "oklab"
) -> tuple[np.ndarray, np.ndarray]:
    """Assign one palette color to each cluster (nearest), keeping lightness order within a ramp.

    Two clusters of similar hue and chroma (OKLab ab distance < 0.06) whose palette colors would invert
    their lightness order swap colors when that costs less than 0.03 of mean error. Returns
    ``(palette index per cluster, OKLab error per cluster)``."""
    pal_rgb = np.asarray(pal_rgb, dtype=np.uint8).reshape(-1, 3)
    pal_lab = srgb_to_oklab(pal_rgb.astype(float))
    cent_rgb = oklab_to_srgb(cent_lab)
    if metric == "oklab":
        d = ((cent_lab[:, None, :] - pal_lab[None]) ** 2).sum(axis=2)
        # T1-1 (Studio flow): keep each material in its own family. A grey steel highlight must not become the
        # palette's cream, nor a red cloth its rust: neutral clusters only take neutral palette colors (when the
        # palette has a few), and a chromatic cluster pays for a hue change of more than 35 degrees.
        cc = np.hypot(cent_lab[:, 1], cent_lab[:, 2])
        pc = np.hypot(pal_lab[:, 1], pal_lab[:, 2])
        ch = np.degrees(np.arctan2(cent_lab[:, 2], cent_lab[:, 1]))
        ph = np.degrees(np.arctan2(pal_lab[:, 2], pal_lab[:, 1]))
        neutral_pal = pc < PAL_NEUTRAL_C
        if neutral_pal.sum() >= 3:
            light_grey = (cc < PAL_NEUTRAL_C * 0.8) & (cent_lab[:, 0] >= 0.3)  # near-black takes any dark color
            d = d + np.where(light_grey[:, None] & ~neutral_pal[None, :], 1.0, 0.0)
        dh = np.abs((ch[:, None] - ph[None, :] + 180.0) % 360.0 - 180.0)
        both = (cc[:, None] >= 0.06) & (pc[None, :] >= 0.06)
        d = d + np.where(both & (dh > 35.0), 0.004 * ((dh - 35.0) / 10.0), 0.0)
    else:
        d = _palette_distances(cent_rgb, pal_rgb, metric).reshape(len(cent_lab), len(pal_rgb))
    a = d.argmin(axis=1)
    err = np.sqrt(((cent_lab - pal_lab[a]) ** 2).sum(axis=1))
    for _ in range(3):
        changed = False
        for i in range(len(a)):
            for j in range(len(a)):
                if i == j:
                    continue
                if np.sqrt(((cent_lab[i, 1:] - cent_lab[j, 1:]) ** 2).sum()) > 0.06:
                    continue
                if cent_lab[i, 0] + 0.03 < cent_lab[j, 0] and pal_lab[a[i], 0] > pal_lab[a[j], 0] + 1e-6:
                    ei = np.sqrt(((cent_lab[i] - pal_lab[a[j]]) ** 2).sum())
                    ej = np.sqrt(((cent_lab[j] - pal_lab[a[i]]) ** 2).sum())
                    if (ei + ej) - (err[i] + err[j]) < 0.03:
                        a[i], a[j] = a[j], a[i]
                        err[i], err[j] = ei, ej
                        changed = True
        if not changed:
            break
    if metric == "oklab":
        a, err = _spread_values(cent_lab, pal_lab, a, err)
    return a, err


def _spread_values(cent_lab: np.ndarray, pal_lab: np.ndarray, a: np.ndarray, err: np.ndarray,
                   max_cost: float = 0.05) -> tuple[np.ndarray, np.ndarray]:
    """Keep value steps through a palette (T1-1, Studio flow): when clusters of one material that are clearly
    apart in lightness (OKLab L 0.05 or more) land on one palette color, the lightest moves to the nearest
    lighter palette color of the same family and the darkest to the nearest darker one, when that costs under
    `max_cost` of OKLab error (three steel shades must not become one grey)."""
    a = a.copy()
    err = err.copy()
    pc = np.hypot(pal_lab[:, 1], pal_lab[:, 2])
    cc = np.hypot(cent_lab[:, 1], cent_lab[:, 2])
    ph = np.degrees(np.arctan2(pal_lab[:, 2], pal_lab[:, 1]))

    def family(i_pal: int) -> np.ndarray:
        if pc[i_pal] < PAL_NEUTRAL_C:
            return np.flatnonzero(pc < PAL_NEUTRAL_C)
        dh = np.abs((ph - ph[i_pal] + 180.0) % 360.0 - 180.0)
        return np.flatnonzero((pc >= PAL_NEUTRAL_C) & (dh <= 30.0))

    for _ in range(2):
        moved = False
        for p_i in np.unique(a):
            members = np.flatnonzero(a == p_i)
            if len(members) < 2:
                continue
            L = cent_lab[members, 0]
            if L.max() - L.min() < 0.05:
                continue
            fam = family(int(p_i))
            for pick, sign in ((members[int(L.argmax())], 1), (members[int(L.argmin())], -1)):
                if abs(cent_lab[pick, 0] - pal_lab[p_i, 0]) < 0.025:
                    continue  # this one is the palette color's own shade
                if (cc[pick] < PAL_NEUTRAL_C) != (pc[p_i] < PAL_NEUTRAL_C):
                    continue
                cand = [q for q in fam if q != p_i and sign * (pal_lab[q, 0] - pal_lab[p_i, 0]) > 0.02]
                if not cand:
                    continue
                q = min(cand, key=lambda q_: abs(pal_lab[q_, 0] - pal_lab[p_i, 0]))
                e_new = float(np.sqrt(((cent_lab[pick] - pal_lab[q]) ** 2).sum()))
                if e_new - err[pick] < max_cost and e_new < 0.12:
                    a[pick], err[pick] = q, e_new
                    moved = True
        if not moved:
            break
    return a, err


# --------------------------------------------------------------------------- line-preserving reduction

def _partition(n_src: int, n_out: int) -> np.ndarray:
    return np.round(np.arange(n_out + 1) * (n_src / n_out)).astype(int)


def _gather(arr: np.ndarray, bx: np.ndarray, by: np.ndarray, fill) -> tuple[np.ndarray, np.ndarray]:
    """Gather (out_h, out_w, ky, kx, ...) blocks of `arr` for partition bounds plus a validity mask."""
    def idx(b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        size = np.maximum(1, b[1:] - b[:-1])
        k = int(size.max())
        i = b[:-1, None] + np.arange(k)[None, :]
        v = np.arange(k)[None, :] < size[:, None]
        return np.minimum(i, (b[:-1] + size - 1)[:, None]), v

    ix, vx = idx(bx)
    iy, vy = idx(by)
    blk = arr[iy[:, None, :, None], ix[None, :, None, :]]
    valid = vy[:, None, :, None] & vx[None, :, None, :]
    return blk, valid


def reduce_labels(
    labels: np.ndarray,
    pal_lab: np.ndarray,
    out_w: int,
    out_h: int,
    alpha_keep: float = ALPHA_KEEP,
    line_contrast: float = LINE_MIN_CONTRAST,
    line_max_l: float = LINE_MAX_L,
    line_width: float = 1.0,
) -> np.ndarray:
    """Reduce a label image (-1 = transparent) to ``out_w x out_h`` keeping line art.

    Each output pixel covers a block of ``r = src / out`` source pixels (any ratio >= 1). It takes the
    block's most common label (votes weighted toward the pixel's exact center), except that a dark line color covering at least ``1/r`` of the block and
    at least `line_contrast` darker than that majority wins (so 1 px outlines and inner lines survive a
    3:1 reduction instead of averaging away). `line_width` is the width of one art line in source pixels
    (1 on a native grid; the model's approximate block when reducing a render that has no reliable grid),
    so a line must cover ``line_width / r`` of the block. The pixel is transparent when under `alpha_keep`
    of the block is opaque."""
    h, w = labels.shape
    k = len(pal_lab)
    bx, by = _partition(w, out_w), _partition(h, out_h)
    blk, valid = _gather(labels, bx, by, -1)
    oh, ow, ky, kx = blk.shape
    flat = np.where(valid, blk, -1).reshape(oh, ow, ky * kx)
    vcount = valid.reshape(oh, ow, ky * kx).sum(axis=2)

    # votes are weighted by distance to the output pixel's true (fractional) center: center sampling for
    # small ratios, a majority over the area for large ones, and never an arbitrary tie
    def axis_w(b: np.ndarray, n_src: int, n_out: int, kk: int) -> np.ndarray:
        r_ = n_src / n_out
        c = (np.arange(n_out) + 0.5) * r_
        pos = b[:-1, None] + np.arange(kk)[None, :] + 0.5
        return np.maximum(0.05, 1.0 - np.abs(pos - c[:, None]) / (r_ / 2 + 0.5))

    wgt = (axis_w(by, h, out_h, ky)[:, None, :, None] * axis_w(bx, w, out_w, kx)[None, :, None, :])
    wgt = np.where(valid, wgt, 0.0).reshape(oh, ow, ky * kx)
    counts = np.zeros((oh, ow, k), dtype=np.int32)
    votes = np.zeros((oh, ow, k))
    for j in range(k):
        hit = flat == j
        counts[..., j] = hit.sum(axis=2)
        votes[..., j] = (hit * wgt).sum(axis=2)
    opaque = counts.sum(axis=2)
    out = np.full((oh, ow), -1, dtype=np.int32)
    keep = opaque >= np.maximum(1, alpha_keep * vcount)
    mode = votes.argmax(axis=2)
    L = pal_lab[:, 0]
    # darkest present label per cell
    present = counts > 0
    Lm = np.where(present, L[None, None, :], np.inf)
    dark = Lm.argmin(axis=2)
    r = max(w / out_w, h / out_h)
    dark_cnt = np.take_along_axis(counts, dark[..., None], axis=2)[..., 0]
    use_dark = (
        (dark != mode)
        & (L[dark] <= line_max_l)
        & (L[mode] - L[dark] >= line_contrast)
        & (dark_cnt >= vcount * min(0.5, max(1.0, line_width) / max(r, 1.0)) - 1e-9)
    )
    pick = np.where(use_dark, dark, mode)
    out[keep] = pick[keep]
    return out


def merge_close_centroids(cent: np.ndarray, weights: np.ndarray, min_dist: float = 0.025) -> np.ndarray:
    """Merge OKLab centroids closer than `min_dist` (P7: no two colors closer than 0.02), weighted by size."""
    c = [np.asarray(v, dtype=float) for v in cent]
    w = [float(v) for v in weights]
    while len(c) > 1:
        arr = np.array(c)
        d = np.sqrt(((arr[:, None] - arr[None]) ** 2).sum(-1))
        np.fill_diagonal(d, np.inf)
        i, j = np.unravel_index(int(d.argmin()), d.shape)
        if d[i, j] >= min_dist:
            break
        # keep the extremes' lightness (an outline must stay ink-dark)
        tot = w[i] + w[j]
        merged = (c[i] * w[i] + c[j] * w[j]) / max(tot, 1e-9)
        c[i], w[i] = merged, tot
        del c[j], w[j]
    return np.array(c)


def merge_rare_labels(labels: np.ndarray, pal_lab: np.ndarray, min_px: int = 4, keep_dist: float | None = None) -> np.ndarray:
    """Recolor labels used by fewer than `min_px` pixels with their nearest (OKLab) frequent label (P7).

    With `keep_dist`, a rare color further than that from every frequent color is kept (an accent)."""
    out = labels.copy()
    valid = out >= 0
    if not valid.any():
        return out
    cnt = np.bincount(out[valid], minlength=len(pal_lab))
    rare = np.flatnonzero((cnt > 0) & (cnt < min_px))
    common = np.flatnonzero(cnt >= min_px)
    if not len(rare) or not len(common):
        return out
    for j in rare:
        d = ((pal_lab[common] - pal_lab[j]) ** 2).sum(axis=1)
        if keep_dist is None or np.sqrt(d.min()) < keep_dist:
            out[out == j] = common[int(d.argmin())]
    return out


def _neighbourhood(labels: np.ndarray) -> np.ndarray:
    h, w = labels.shape
    p = np.pad(labels, 1, constant_values=-1)
    return np.stack([p[1 + dy: 1 + dy + h, 1 + dx: 1 + dx + w]
                     for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dy, dx) != (0, 0)], axis=-1)


def clean_orphan_labels(labels: np.ndarray, pal_lab: np.ndarray, max_contrast: float = 0.14, passes: int = 3) -> np.ndarray:
    """Recolor isolated pixels (no 8-neighbour of the same label) with their neighbourhood's majority label
    when they differ from it by under `max_contrast` OKLab: speckle, not detail (a high-contrast eye or glint
    pixel is kept). Only colors change; the silhouette never does."""
    out = labels.copy()
    for _ in range(passes):
        neigh = _neighbourhood(out)
        same = (neigh == out[..., None]).any(axis=-1)
        orphan = (out >= 0) & ~same
        if not orphan.any():
            break
        changed = False
        for y, x in zip(*np.nonzero(orphan)):
            nb = neigh[y, x]
            nb = nb[nb >= 0]
            if len(nb) < 2:
                continue
            vals, cnt = np.unique(nb, return_counts=True)
            m = int(vals[cnt.argmax()])
            if np.sqrt(((pal_lab[m] - pal_lab[out[y, x]]) ** 2).sum()) < max_contrast:
                out[y, x] = m
                changed = True
        if not changed:
            break
    return out


def merge_short_runs(labels: np.ndarray, pal_lab: np.ndarray, max_run: int = 2, flat_share: float = 0.7,
                     max_streak: float = 0.25) -> np.ndarray:
    """T1-4: clean flat bands of an opaque scene (sky, water) at 1x.

    * specks: horizontal runs of 1 to `max_run` px with one and the same color above, below and on both sides
      (and `flat_share` of the rows around it in that color) take that color;
    * streaks: runs 1 or 2 rows tall and at most `max_streak` of the width long whose rows directly above and
      below are each one single color over the whole span (plus a pixel either side), the two the same or
      neighbours in a gradient (OKLab under 0.06 apart), take the color above: the dashes a
      model draws across a sunset sky. A horizon, a roof edge or a rail keeps a different color on one side and
      stays."""
    out = labels.copy()
    h, w = out.shape
    if h < 3 or w < 3:
        return out
    lim = max(3, int(w * max_streak))
    for y in range(1, h - 1):
        row = out[y]
        x = 0
        while x < w:
            x1 = x
            while x1 + 1 < w and row[x1 + 1] == row[x]:
                x1 += 1
            n = x1 - x + 1
            v = row[x]
            if v >= 0 and n <= lim:
                lo, hi = max(0, x - 1), min(w, x1 + 2)
                for t in (1, 2):
                    if y + t >= h:
                        break
                    if t == 2 and not (out[y + 1, x:x1 + 1] == v).all():
                        break
                    up, dn = out[y - 1, lo:hi], out[y + t, lo:hi]
                    c, c2 = up[0], dn[0]
                    near = c == c2 or (c >= 0 and c2 >= 0 and float(np.sqrt(((pal_lab[c] - pal_lab[c2]) ** 2).sum())) < 0.06)
                    if c >= 0 and c != v and c2 != v and (up == c).all() and (dn == c2).all() and near:
                        if n <= max_run:
                            band = np.concatenate([out[y - 1, max(0, x - 3):min(w, x1 + 4)],
                                                   out[y + t, max(0, x - 3):min(w, x1 + 4)]])
                            if (band == c).mean() < flat_share:
                                break
                        out[y:y + t, x:x1 + 1] = c
                        break
            x = x1 + 1
    return out


def unify_outline_labels(labels: np.ndarray, pal_lab: np.ndarray, dark_l: float = 0.32, max_dist: float = 0.12) -> np.ndarray:
    """Give the silhouette one outline color: dark boundary pixels (4-adjacent to transparency) take the
    most common dark boundary color when they are within `max_dist` OKLab of it (P8: one outline policy)."""
    out = labels.copy()
    op = out >= 0
    if not op.any():
        return out
    p = np.pad(~op, 1, constant_values=True)
    edge = op & (p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:])
    lab_l = np.where(op, pal_lab[np.maximum(out, 0), 0], 1.0)
    dark_edge = edge & (lab_l <= dark_l)
    if dark_edge.sum() < 4:
        return out
    vals, cnt = np.unique(out[dark_edge], return_counts=True)
    main = int(vals[cnt.argmax()])
    for v in vals:
        if v != main and np.sqrt(((pal_lab[v] - pal_lab[main]) ** 2).sum()) < max_dist:
            out[dark_edge & (out == v)] = main
    return out


# --------------------------------------------------------------------------- selective dither

def gradient_mask(cell_lab: np.ndarray, opaque: np.ndarray, min_side: int = 16, edge: float = 0.05) -> np.ndarray:
    """Where ordered dither may go: smooth regions (no local edge above `edge` OKLab L) that contain a
    `min_side` x `min_side` square of smooth pixels and actually change lightness (a real gradient)."""
    L = cell_lab[..., 0]
    h, w = L.shape
    p = np.pad(L, 1, mode="edge")
    loc = np.max(np.stack([np.abs(p[1 + dy: 1 + dy + h, 1 + dx: 1 + dx + w] - L)
                           for dy in (-1, 0, 1) for dx in (-1, 0, 1)]), axis=0)
    smooth = opaque & (loc < edge)
    if h < min_side or w < min_side:
        return np.zeros_like(smooth)
    # opening with a min_side square: erode (all-smooth window) then dilate back
    ii = np.pad(smooth.astype(np.int32), ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    k = min_side
    win = ii[k:, k:] - ii[:-k, k:] - ii[k:, :-k] + ii[:-k, :-k]
    full = win == k * k  # (h-k+1, w-k+1): window starting at (y, x) is all smooth
    grown = np.zeros((h + 1, w + 1), dtype=np.int32)
    ys, xs = np.nonzero(full)
    if not len(ys):
        return np.zeros_like(smooth)
    np.add.at(grown, (ys, xs), 1)
    np.add.at(grown, (ys, xs + k), -1)
    np.add.at(grown, (ys + k, xs), -1)
    np.add.at(grown, (ys + k, xs + k), 1)
    cover = grown.cumsum(0).cumsum(1)[:h, :w] > 0
    m = cover & smooth
    # a gradient, not a flat fill: the lightness inside the region must travel
    if m.any() and np.ptp(L[m]) < 0.04:
        return np.zeros_like(smooth)
    return m


# --------------------------------------------------------------------------- the pipeline

FIT_MODES = ("canvas", "region", "subject")
OUTLINE_MODES = ("none", "auto", "black")
OUTLINE_DARK_L = 0.35  # a boundary pixel this dark (OKLab L) already outlines the art
OUTLINE_DARK_SHARE = 0.6  # BC7: add an outline only when under 60% of the boundary is dark


def _key_tol(spread: float) -> float:
    return float(min(0.16, max(0.08, 3.0 * spread + 0.03)))


def outline_share(rgba: np.ndarray, dark_l: float = OUTLINE_DARK_L) -> float:
    """Share of the silhouette boundary (opaque pixels 4-adjacent to transparency) that is dark."""
    a = np.asarray(rgba)
    op = a[..., 3] >= 128
    if not op.any():
        return 0.0
    p = np.pad(~op, 1, constant_values=True)
    edge = op & (p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:])
    if not edge.any():
        return 0.0
    L = srgb_to_oklab(a[..., :3][edge].astype(float))[:, 0]
    return float((L <= dark_l).mean())


def _ring(op: np.ndarray) -> np.ndarray:
    p = np.pad(op, 1, constant_values=False)
    return ~op & (p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:])


def pixelize_render(
    raw: Image.Image,
    size: tuple[int, int],
    *,
    fit: str = "canvas",
    region: tuple[int, int, int, int] | None = None,
    anchor: str = "center",
    transparent: bool = False,
    key_color: tuple[int, int, int] | None = None,
    palette=None,
    colors: int = 16,
    metric: str = "oklab",
    dither: str = "none",
    despill: bool = True,
    outline: str = "none",
    remove_shadow: bool = True,
    crop_frame: bool | None = None,
    margin: int = 1,
    return_reference: bool = False,
    grid_snap: bool = False,
):
    """Pixelize a diffusion render on its own pixel grid and reduce it to exactly `size`.

    Steps: measure the real background on the render's border ring (transparent output) and crop a
    drawn frame (opaque output); detect the native grid (:func:`detect_grid`) and resample one color
    per art pixel (:func:`resample_grid`), or keep the render as is when it has no reliable grid; key
    the background by OKLab distance including enclosed gaps, despill, drop a baked ground shadow;
    cluster colors in OKLab (auto palette of `colors`, or clusters mapped onto `palette`); reduce with
    :func:`reduce_labels` when the art is finer than the target (never upsample); clean rare colors and
    low-contrast orphans; add a 1 px outline only when the art lacks one (`outline` ``"auto"``: darkest
    color, ``"black"``: #000000).

    `fit`: ``"canvas"`` maps the whole render (center-cropped to the target aspect) onto `size`;
    ``"region"`` maps `region` (x0, y0, x1, y1) of the render exactly onto `size` (draft-guided renders,
    where the draft fixes the pose); ``"subject"`` crops to the keyed subject and fits it inside `size`
    keeping its aspect (`anchor` ``"bottom"`` puts the feet on the bottom row, ``"center"`` centers it).

    Returns ``(image, info)``, plus the aligned area-downscaled reference image (for fidelity) with
    `return_reference`. ``info`` has ``native_size`` (art pixels the render really has, for the mapped
    area), ``block``, ``grid_score``, ``grid_reliable``, ``reduction`` (native / output, 1.0 = one art
    pixel per output pixel), ``grid_fit`` (``native``, ``reduced``, ``padded`` or ``stretched``),
    ``palette_fit`` (mean OKLab error the palette adds, 0 for an auto palette), ``palette_worst``,
    ``colors_used``, ``outline_added``, ``bg_color``, ``frame_sides``, ``ground_shadow_px``.

    `grid_snap` (T1-4, opaque ``"canvas"`` fit with a reliable grid): never merge art pixels by a fractional
    factor. A grid within 4% of `size` is cropped or edge-padded to it 1:1; within 25% the art is kept on its
    own grid at its own size; further off it is reduced by a whole factor (2:1, 3:1, ...). The image is then
    ``output_size`` (reported, with a warning when it differs from `size`) and isolated 1-2 px runs inside flat
    bands are merged (no dashes across a sky).
    """
    if fit not in FIT_MODES:
        raise InputError(f"unknown fit {fit!r}; expected one of {FIT_MODES}", param="fit")
    if outline not in OUTLINE_MODES:
        raise InputError(f"unknown outline {outline!r}; expected one of {OUTLINE_MODES}", param="outline")
    if metric not in METRICS:
        raise InputError(f"unknown metric {metric!r}; expected one of {METRICS}", param="metric")
    if dither not in DITHERS:
        raise InputError(f"unknown dither {dither!r}; expected one of {DITHERS}", param="dither")
    tw, th = (int(v) for v in check_size(size))
    pal = palette_colors(palette)
    colors = int(colors) if colors else 16
    rgb_full = np.asarray(raw.convert("RGB"))
    info: dict = {}
    warnings: list[str] = []

    bg_rgb = None
    if transparent:
        meas = measure_background(rgb_full)
        if not meas["uniform"] and anchor == "bottom":
            meas3 = measure_background(rgb_full, exclude_bottom=True)
            if meas3["uniform"]:
                meas = meas3
        bg_rgb = meas["rgb"] if (meas["uniform"] or key_color is None) else tuple(int(v) for v in key_color)
        info["bg_color"] = key_hex(bg_rgb)
        info["bg_spread"] = meas["spread"]
        tol = _key_tol(meas["spread"])
    if region is not None:
        x0, y0, x1, y1 = (int(v) for v in region)
        rgb = rgb_full[y0:y1, x0:x1]
    else:
        rgb = rgb_full
    if crop_frame is None:
        crop_frame = fit == "canvas" and not transparent
    info["frame_sides"] = []
    if crop_frame:
        fr = detect_frame(rgb)
        if fr["sides"]:
            fx0, fy0, fx1, fy1 = fr["box"]
            rgb = rgb[fy0:fy1, fx0:fx1]
            info["frame_sides"] = fr["sides"]
    if fit == "canvas":
        h, w = rgb.shape[:2]
        ta = tw / th
        if w / h > ta * 1.01:
            cw = int(round(h * ta))
            ox = (w - cw) // 2
            rgb = rgb[:, ox:ox + cw]
        elif ta > (w / h) * 1.01:
            ch = int(round(w / ta))
            oy = (h - ch) // 2
            rgb = rgb[oy:oy + ch]
    rgb = np.ascontiguousarray(rgb)
    h, w = rgb.shape[:2]

    g = detect_grid(rgb)
    info["grid_score"] = g["score"]
    info["grid_reliable"] = g["reliable"]
    if g["reliable"]:
        xs, ys = grid_lines(rgb, g["block"], 1), grid_lines(rgb, g["block"], 0)
        native, _ = resample_grid(rgb, None, xs, ys)
        block = g["block"]
    else:
        xs, ys = np.arange(w + 1), np.arange(h + 1)
        native = rgb.copy()
        block = 1.0
    # width of one art line in `native` pixels (the unreliable block estimate still says how thick lines are)
    line_width = 1.0 if g["reliable"] else float(min(6.0, max(1.0, g["block"])))
    info["block"] = round(float(block), 2)
    nh, nw = native.shape[:2]

    alpha = np.full((nh, nw), 255, dtype=np.uint8)
    info["ground_shadow_px"] = 0
    if transparent:
        dist = background_distance(native, bg_rgb)
        # T1-5: a model that ignored the requested key and painted white or black around the subject also uses
        # that color inside it (eye whites, teeth, black hair): then only the border-connected backdrop is keyed
        off_key = key_color is not None and float(np.sqrt(((srgb_to_oklab(np.asarray(key_color, dtype=float))
                                                            - srgb_to_oklab(np.asarray(bg_rgb, dtype=float))) ** 2
                                                           ).sum())) > 0.1
        bgm = key_mask(dist, tol, enclosed_tol=-1.0 if off_key and _is_neutral(bg_rgb) else None)
        alpha[bgm] = 0
        if key_color is not None:
            # T1-3: the model painted the requested key as a plate (a hexagon, a disc) on another background:
            # flat key-colored regions that touch the background are background too
            kd = background_distance(native, key_color)
            if float(np.sqrt(((srgb_to_oklab(np.asarray(key_color, dtype=float))
                               - srgb_to_oklab(np.asarray(bg_rgb, dtype=float))) ** 2).sum())) > 0.1:
                plate = (kd <= max(tol, 0.1)) & (alpha >= 128)
                if plate.any():
                    labels_k, n_k = label_components(plate, 4)
                    touch = _neighbors_any(alpha < 128) & plate
                    hit = np.unique(labels_k[touch])
                    hit = hit[hit > 0]
                    if len(hit):
                        m_k = np.isin(labels_k, hit)
                        alpha[m_k] = 0
                        info["key_plate_px"] = int(m_k.sum())
        if despill:
            native, alpha = despill_edges(native, alpha, bg_rgb)
        # T1-2: key-hued blends on the edge and key-colored gaps inside the subject
        native, alpha, info["key_fringe_removed"] = remove_key_fringe(native, alpha, bg_rgb)
        if info.get("key_plate_px"):
            native, alpha, n_plate = remove_key_fringe(native, alpha, key_color)
            info["key_fringe_removed"] += n_plate
        if remove_shadow:
            sh = ground_shadow_mask(native, alpha >= 128, bg_rgb)
            if sh.any():
                alpha[sh] = 0
                info["ground_shadow_px"] = int(round(sh.sum() * block * block))

    # ---- geometry: which native area maps to how many output pixels
    if transparent and (alpha >= 128).any():
        # specks left by keying (a stray shadow pixel, a noisy corner) must not stretch the subject's box
        labels_n, n_n = label_components(alpha >= 128, 8)
        if n_n > 1:
            cnt_n = np.bincount(labels_n.ravel(), minlength=n_n + 1)
            cnt_n[0] = 0
            keep_n = cnt_n >= max(3, 0.02 * cnt_n.max())
            keep_n[0] = False
            alpha[~keep_n[labels_n]] = 0
    op_native = alpha >= 128
    sx0, sy0, sx1, sy1 = 0, 0, nw, nh
    if fit == "subject" and op_native.any():
        yy, xx = np.nonzero(op_native)
        sx0, sx1, sy0, sy1 = int(xx.min()), int(xx.max()) + 1, int(yy.min()), int(yy.max()) + 1
    src = native[sy0:sy1, sx0:sx1]
    src_a = alpha[sy0:sy1, sx0:sx1]
    bw, bh = sx1 - sx0, sy1 - sy0
    if fit == "subject":
        m = max(0, int(margin))
        aw, ah = max(1, tw - 2 * m), max(1, th - 2 * m)
        s = max(bw / aw, bh / ah)
        if s < 1.0:
            s = 1.0
            info["grid_fit"] = "padded"
            warnings.append(f"the art is coarser than {tw}x{th} ({bw}x{bh} art pixels); it was placed at 1:1 "
                            "and padded (render at a higher --res or use a smaller --size)")
        ow, oh = min(aw, max(1, int(round(bw / s)))), min(ah, max(1, int(round(bh / s))))
    elif grid_snap and g["reliable"] and not transparent:
        r0 = bw / tw
        if 0.96 <= r0 <= 1.04:
            # a few art pixels off: crop (or pad with the edge) to the exact canvas, 1:1
            cx0, cy0 = max(0, (bw - tw) // 2), max(0, (bh - th) // 2)
            src = src[cy0:cy0 + th, cx0:cx0 + tw]
            src_a = src_a[cy0:cy0 + th, cx0:cx0 + tw]
            py, px = th - src.shape[0], tw - src.shape[1]
            if py > 0 or px > 0:
                pads = ((py // 2, py - py // 2), (px // 2, px - px // 2))
                src = np.pad(src, pads + ((0, 0),), mode="edge")
                src_a = np.pad(src_a, pads, mode="edge")
            bw, bh = tw, th
            ow, oh = tw, th
        else:
            k_ = 1 if 0.75 <= r0 <= 1.25 or r0 < 0.75 else max(2, int(round(r0)))
            ow, oh = max(1, int(round(bw / k_))), max(1, int(round(bh / k_)))
            info["grid_fit"] = "native" if k_ == 1 else "reduced"
            warnings.append(f"the model drew {bw}x{bh} art pixels for a {tw}x{th} canvas; the image is "
                            f"{ow}x{oh} on its own grid ({'1:1' if k_ == 1 else f'{k_}:1'}) instead of merging pixels "
                            f"{r0:.2f}:1 (render at a different --res for exactly {tw}x{th})")
        info["output_size"] = [int(ow), int(oh)]
    else:
        ow, oh = tw, th
        if bw < tw * 0.97 or bh < th * 0.97:
            # Coarser than the target on an opaque canvas: the only way to fill it is a non-integer
            # stretch. Resample the render itself on the target grid (uneven pixels) and say so.
            info["grid_fit"] = "stretched"
            warnings.append(f"the render has only {bw}x{bh} art pixels for a {tw}x{th} target; pixels were "
                            "stretched unevenly (use a smaller --size or a higher --res)")
            src, src_a = downsample(rgb, np.full(rgb.shape[:2], 255, np.uint8), w / tw, h / th)
            if transparent:
                d2 = background_distance(src, bg_rgb)
                src_a = np.where(key_mask(d2, tol), 0, 255).astype(np.uint8)
            bw, bh = tw, th
    r = max(bw / ow, bh / oh)
    info.setdefault("grid_fit", "reduced" if r > 1.02 else "native")
    # in art pixels: without a reliable grid the render is reduced from its own pixels, but its art is still
    # drawn on roughly `line_width` px blocks, so that is what the user is told
    lw = 1.0 if info["grid_fit"] == "stretched" else line_width
    info["native_size"] = [int(round(bw / lw)), int(round(bh / lw))]
    info["reduction"] = round(float(max(1.0, r / lw)) if lw > 1 else float(r), 3)

    # ---- quantize in OKLab
    op = src_a >= 128
    labels = np.full(src.shape[:2], -1, dtype=np.int32)
    if op.any():
        px = src[op]
        coarse = (px >> 2) << 2 | 2  # 6 bits per channel for clustering speed
        ucols, ucnt, _ = _unique_weighted(coarse)
        ulab = srgb_to_oklab(ucols.astype(float))
        k = colors if pal is None else max(2, colors)
        cent = oklab_kmeans(ulab, k, weights=ucnt)
        ua = ((ulab[:, None, :] - cent[None]) ** 2).sum(axis=2).argmin(axis=1)
        cent = merge_close_centroids(cent, np.bincount(ua, weights=ucnt, minlength=len(cent)))
        plab = srgb_to_oklab(px.astype(float))
        a = ((plab[:, None, :] - cent[None]) ** 2).sum(axis=2).argmin(axis=1)
        csize = np.bincount(a, minlength=len(cent)).astype(float)
        if pal is not None:
            pidx, perr = map_clusters_to_palette(cent, csize, pal, metric)
            used = np.unique(pidx)
            final_rgb = pal[used].astype(np.uint8)
            remap = {int(p): i for i, p in enumerate(used)}
            a = np.array([remap[int(pidx[j])] for j in a], dtype=np.int32) if len(a) else a
            share = csize / max(1.0, csize.sum())
            # T1-3: ink (near-black outlines and lines) drawn in the palette's darkest color is the palette's
            # design, not a misfit (icons on NES palettes failed palette_fit for their black outline)
            pal_lab_ = srgb_to_oklab(pal.astype(float))
            darkest = float(pal_lab_[:, 0].min())
            ink = (cent[:, 0] < 0.2) & (pal_lab_[pidx, 0] <= darkest + 0.08)
            perr_fit = np.where(ink, 0.0, perr)
            info["palette_fit"] = round(float((perr_fit * share).sum()), 4)
            worst = [j for j in np.argsort(-perr_fit) if share[j] >= 0.01 and perr_fit[j] > 0][:2]
            info["palette_worst"] = [[key_hex(tuple(int(v) for v in _to_u8(oklab_to_srgb(cent[j])))),
                                      key_hex(tuple(int(v) for v in pal[pidx[j]])), round(float(perr[j]), 4)]
                                     for j in worst]
        else:
            final_rgb = _to_u8(oklab_to_srgb(cent))
            info["palette_fit"] = 0.0
            info["palette_worst"] = []
        labels[op] = a
    else:
        final_rgb = np.zeros((1, 3), dtype=np.uint8)
        info["palette_fit"] = 0.0
        info["palette_worst"] = []
    final_lab = srgb_to_oklab(final_rgb.astype(float))

    # ---- reduce (never upsample)
    if r > 1.0001 or (ow, oh) != (bw, bh):
        out_l = reduce_labels(labels, final_lab, ow, oh, line_width=line_width)
    else:
        out_l = labels
    if dither != "none" and (out_l >= 0).any():
        out_l = _dither_gradients(out_l, src, src_a, final_rgb, final_lab, ow, oh, dither)
    if transparent:
        out_l = unify_outline_labels(out_l, final_lab)
    out_l = clean_orphan_labels(out_l, final_lab)
    if grid_snap and not transparent:
        out_l = merge_short_runs(out_l, final_lab)
    n_op = int((out_l >= 0).sum())
    if n_op >= 64:
        out_l = merge_rare_labels(out_l, final_lab, min_px=4 if n_op >= 256 else 2)

    out = np.zeros((oh, ow, 4), dtype=np.uint8)
    vis = out_l >= 0
    out[vis, :3] = final_rgb[out_l[vis]]
    out[vis, 3] = 255
    if transparent:
        # T1-2 again on the output: a cluster color made of blended edge pixels can still be key-hued
        for key_ in ([bg_rgb, key_color] if info.get("key_plate_px") else [bg_rgb]):
            o_rgb, o_a, n_fix = remove_key_fringe(out[..., :3], out[..., 3], key_, snap=True)
            if n_fix:
                out = np.dstack([o_rgb, o_a])
                info["key_fringe_removed"] = info.get("key_fringe_removed", 0) + n_fix
        out = np.asarray(_drop_specks(Image.fromarray(out, "RGBA")))
    info["outline_added"] = False
    ring_px = np.zeros(out.shape[:2], dtype=bool)
    info["outline_share"] = round(outline_share(out), 3) if transparent else None
    if transparent and outline != "none" and (out[..., 3] >= 128).any():
        if info["outline_share"] < OUTLINE_DARK_SHARE:
            if outline == "black":
                oc = np.array([0, 0, 0], dtype=np.uint8)
            else:
                used_l = np.unique(out_l[out_l >= 0])
                j = used_l[np.argmin(final_lab[used_l, 0])]
                oc = final_rgb[j]
                if final_lab[j, 0] > 0.3:
                    dl = final_lab[j].copy()
                    dl[0] = 0.2
                    dl[1:] *= 0.6
                    oc = _to_u8(oklab_to_srgb(dl))
            pad = np.zeros((oh + 2, ow + 2, 4), dtype=np.uint8)
            pad[1:-1, 1:-1] = out
            ring = _ring(pad[..., 3] >= 128)
            pad[ring, :3] = oc
            pad[ring, 3] = 255
            out = pad
            ring_px = ring
            info["outline_added"] = True
            info["outline_color"] = key_hex(tuple(int(v) for v in oc))

    if grid_snap and "output_size" in info:
        tw, th = info["output_size"]
    # ---- place on the target canvas
    canvas = np.zeros((th, tw, 4), dtype=np.uint8)
    ring_canvas = np.zeros((th, tw), dtype=bool)
    ch_, cw_ = out.shape[:2]
    if fit == "subject":
        opm = out[..., 3] >= 128
        if opm.any():
            yy, xx = np.nonzero(opm)
            out = out[yy.min(): yy.max() + 1, xx.min(): xx.max() + 1]
            ring_px = ring_px[yy.min(): yy.max() + 1, xx.min(): xx.max() + 1]
        ch_, cw_ = out.shape[:2]
        cw_, ch_ = min(cw_, tw), min(ch_, th)
        out, ring_px = out[:ch_, :cw_], ring_px[:ch_, :cw_]
        ox = (tw - cw_) // 2
        oy = th - ch_ if anchor == "bottom" else (th - ch_) // 2
        canvas[oy:oy + ch_, ox:ox + cw_] = out
        ring_canvas[oy:oy + ch_, ox:ox + cw_] = ring_px
        place = (ox, oy, info["outline_added"])
    else:
        if info["outline_added"]:
            # the canvas edge clips the ring; keep the ring pixels that fall inside
            out, ring_px = out[1:-1, 1:-1].copy(), ring_px[1:-1, 1:-1]
        canvas[:oh, :ow] = out[:oh, :ow]
        ring_canvas[:oh, :ow] = ring_px[:oh, :ow]
        place = (0, 0, False)
    im = Image.fromarray(canvas, "RGBA")
    opq = canvas[..., 3] >= 128
    info["colors_used"] = int(len(np.unique(canvas[..., :3][opq].reshape(-1, 3), axis=0))) if opq.any() else 0
    info["warnings"] = warnings
    if not return_reference:
        return im, info

    # ---- aligned reference: the same art area, area-downscaled (fidelity)
    ref = np.zeros((th, tw, 4), dtype=np.uint8)
    if info["grid_fit"] == "stretched":
        rx0, ry0, rx1, ry1 = 0, 0, w, h
    else:
        rx0, rx1 = int(xs[sx0]), int(xs[sx1])
        ry0, ry1 = int(ys[sy0]), int(ys[sy1])
    a_raw = np.zeros((h, w), dtype=np.uint8)
    if transparent and info["grid_fit"] != "stretched":
        # expand the native alpha back onto the render through the cell bounds
        ex = np.searchsorted(xs, np.arange(w), side="right") - 1
        ey = np.searchsorted(ys, np.arange(h), side="right") - 1
        vx = (ex >= 0) & (ex < nw)
        vy = (ey >= 0) & (ey < nh)
        sub = alpha[np.clip(ey, 0, nh - 1)[:, None], np.clip(ex, 0, nw - 1)[None, :]]
        a_raw = np.where(vy[:, None] & vx[None, :], sub, 0).astype(np.uint8)
    else:
        a_raw[:] = 255
    crop_rgb = rgb[ry0:ry1, rx0:rx1].astype(float)
    crop_a = a_raw[ry0:ry1, rx0:rx1].astype(float) / 255.0
    pre = np.dstack([crop_rgb * crop_a[..., None], crop_a * 255.0])
    pim = Image.fromarray(np.clip(pre, 0, 255).astype(np.uint8), "RGBA")
    small = np.asarray(pim.resize((ow, oh), Image.BOX)).astype(float)
    sa = small[..., 3:4] / 255.0
    small_rgb = np.where(sa > 0, small[..., :3] / np.maximum(sa, 1e-6), 0)
    refo = np.dstack([np.clip(small_rgb, 0, 255), small[..., 3]]).astype(np.uint8)
    ox, oy, outlined = place
    if fit == "subject":
        if outlined:
            ox, oy = ox + 1, oy + 1
        hh, ww = min(oh, th - oy), min(ow, tw - ox)
        ref[oy:oy + hh, ox:ox + ww] = refo[:hh, :ww]
    else:
        ref[:oh, :ow] = refo
    # the added outline is part of the intended output: the reference carries the same ring
    if ring_canvas.any():
        ref[ring_canvas] = canvas[ring_canvas]
    return im, info, Image.fromarray(ref, "RGBA")


def icon_contour(im: Image.Image, dark_l: float = 0.3) -> Image.Image:
    """T1-6: one contour for an icon set: a 1 px outline in one color, the darkest color of the icon.

    Where the outline is two pixels thick (a dark edge with dark pixels right inside it) the outer pixel is
    dropped; where the edge is not dark a 1 px ring is added outside it (inside the canvas); every edge pixel
    then takes the darkest color. Interior pixels are untouched."""
    arr = np.array(im.convert("RGBA"))
    op = arr[..., 3] >= 128
    if op.sum() < 8:
        return Image.fromarray(arr, "RGBA")
    L = srgb_to_oklab(arr[..., :3].astype(float))[..., 0]
    dark = op & (L <= dark_l)
    # strip the outer layer of a doubled outline
    edge = op & _neighbors_any(~op)
    inner = op & ~edge
    p_in = np.pad(inner & dark, 1, constant_values=False)
    inward_dark = p_in[:-2, 1:-1] | p_in[2:, 1:-1] | p_in[1:-1, :-2] | p_in[1:-1, 2:]
    p_in2 = np.pad(inner & ~dark, 1, constant_values=False)
    inward_light = p_in2[:-2, 1:-1] | p_in2[2:, 1:-1] | p_in2[1:-1, :-2] | p_in2[1:-1, 2:]
    strip = edge & dark & inward_dark & ~inward_light
    if strip.sum() >= 0.3 * max(1, (edge & dark).sum()):
        arr[strip] = 0
        op = arr[..., 3] >= 128
        # corners of the stripped layer are left hanging by a diagonal: drop them too
        p_op = np.pad(op, 1, constant_values=False)
        n4 = (p_op[:-2, 1:-1].astype(int) + p_op[2:, 1:-1] + p_op[1:-1, :-2] + p_op[1:-1, 2:])
        hang = op & dark & (n4 == 0)
        arr[hang] = 0
        op = arr[..., 3] >= 128
    used = arr[..., :3][op]
    Lu = srgb_to_oklab(used.astype(float))[:, 0]
    ink = tuple(int(v) for v in used[int(np.argmin(Lu))])
    if srgb_to_oklab(np.asarray(ink, dtype=float))[0] > dark_l:
        lab = srgb_to_oklab(np.asarray(ink, dtype=float))
        lab[0] = 0.2
        lab[1:] *= 0.6
        ink = tuple(int(v) for v in _to_u8(oklab_to_srgb(lab)))
    L = srgb_to_oklab(arr[..., :3].astype(float))[..., 0]
    edge = op & _neighbors_any(~op)
    light_edge = edge & (L > dark_l)
    # a ring outside the light edge pixels
    p = np.pad(light_edge, 1, constant_values=False)
    ring = ~op & (p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:])
    arr[ring, :3] = ink
    arr[ring, 3] = 255
    op = arr[..., 3] >= 128
    L = srgb_to_oklab(arr[..., :3].astype(float))[..., 0]
    edge = op & _neighbors_any(~op)
    arr[edge & (L <= dark_l + 0.05), :3] = ink
    # dark colors the contour left with a pixel or two join the ink (no rare near-duplicates, P7)
    k = (arr[..., 0].astype(np.int64) << 16) | (arr[..., 1].astype(np.int64) << 8) | arr[..., 2]
    vals, cnt = np.unique(k[op], return_counts=True)
    for v, c in zip(vals, cnt):
        if c < 4:
            m = op & (k == v)
            if float(srgb_to_oklab(arr[..., :3][m][0].astype(float))[0]) <= dark_l + 0.05:
                arr[m, :3] = ink
    return Image.fromarray(arr, "RGBA")


def _drop_specks(im: Image.Image, min_px: int = 3, min_ratio: float = 0.04) -> Image.Image:
    """Remove detached specks (8-connected components under `min_px` or `min_ratio` of the largest)."""
    arr = np.array(im.convert("RGBA"))
    op = arr[..., 3] >= 128
    labels, n = label_components(op, 8)
    if n <= 1:
        return Image.fromarray(arr, "RGBA")
    cnt = np.bincount(labels.ravel(), minlength=n + 1)
    cnt[0] = 0
    big = cnt.max()
    drop = (cnt < min_px) | (cnt < big * min_ratio)
    drop[0] = False
    kill = drop[labels]
    arr[kill] = 0
    return Image.fromarray(arr, "RGBA")


def _dither_gradients(out_l, src, src_a, final_rgb, final_lab, ow, oh, dither):
    """Ordered dither between the two nearest colors, only inside real gradients of the source (P3)."""
    h, w = src.shape[:2]
    bx, by = _partition(w, ow), _partition(h, oh)
    lab = srgb_to_oklab(src.astype(float))
    blk, valid = _gather(lab, bx, by, 0.0)
    opb, _ = _gather((src_a >= 128).astype(float), bx, by, 0.0)
    wgt = valid[..., None] * opb[..., None]
    mean = (blk * wgt).sum(axis=(2, 3)) / np.maximum(1e-9, wgt.sum(axis=(2, 3)))
    mask = gradient_mask(mean, out_l >= 0)
    if not mask.any():
        return out_l
    thr = dither_threshold((oh, ow), dither)
    d = ((mean[..., None, :] - final_lab[None, None]) ** 2).sum(axis=-1)
    o = np.argsort(d, axis=-1)
    a, b = o[..., 0], o[..., 1]
    la, lb = final_lab[a], final_lab[b]
    seg = lb - la
    t = ((mean - la) * seg).sum(-1) / np.maximum(1e-9, (seg ** 2).sum(-1))
    t = np.clip(t, 0, 1)
    pick = np.where(t > thr + 0.5, b, a)
    out = out_l.copy()
    out[mask] = pick[mask]
    return out
