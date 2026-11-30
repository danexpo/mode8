"""mode8.maps: 2D lighting maps for pixel-art sprites (normal maps + emission masks).

Everything here is pure Pillow + NumPy:

  * :func:`height_field` turns a sprite's opaque silhouette (optionally split by a part-label map,
    so limbs and weapons bevel separately from the torso) into a bevelled height map using an
    exact Euclidean distance-to-edge transform and a hemisphere profile,
  * :func:`normal_map_image` derives a tangent-space normal map from it, optionally quantized into
    a few azimuth directions and tilt bands so dynamic lights read as crisp pixel-art shading
    instead of smooth 3D gradients,
  * :func:`emission_mask_image` isolates glowing pixels (neon, flames, gems) with foliage-safe
    OKLab presets (``auto`` / ``neon`` / ``flame`` / ``none``) unioned with explicit colors, minus
    an optional exclude list,
  * Godot 4 helpers emit a ``CanvasTexture`` (diffuse + normal, nearest filtering) and an additive
    ``canvas_item`` emission shader/material, and :func:`export_lighting_maps_for_atlas` writes
    normal/emission atlases aligned pixel-for-pixel with a :func:`mode8.export.pack_atlas` atlas.

Normal-map convention (Godot 4 / OpenGL, "Y+ up"): red = +X points right, green = +Y points UP
(towards the top of the image, i.e. decreasing pixel row), blue = +Z points out of the screen
towards the viewer. Encoding is ``round((n * 0.5 + 0.5) * 255)``; a flat pixel is ``(128, 128, 255)``.
"""
from __future__ import annotations

import glob
import math
import numbers
import os
import re

import numpy as np
from PIL import Image

from .errors import InputError, NotFoundError, validate_output_name
from . import _fsio
from .godot_paths import check_ref, godot_ref, normalize_prefix
from .pixelize import srgb_to_oklab

# Kept as an alias so callers looking for the private OKLab helper name keep working.
_rgb_to_oklab = srgb_to_oklab

NEUTRAL_NORMAL = (128, 128, 255, 0)
_ALPHA_OPAQUE = 128
_EXACT_EDT_MAX_RADIUS = 16
_MAX_BEVEL = 256.0

# Tilt bands for quantized normals: (upper bound of the band in radians, representative tilt).
_TILT_BANDS = (
    (math.radians(15.0), 0.0),                 # flat: faces the viewer
    (math.radians(42.0), math.radians(30.0)),  # mid: soft bevel
    (math.inf, math.radians(55.0)),            # steep: rim / silhouette edge
)

_HEX_RE = re.compile(r"#?([0-9a-fA-F]{6})")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")

RGB = tuple[int, int, int]


# ---------------------------------------------------------------------------
# validation helpers
# ---------------------------------------------------------------------------

def _finite(value, label: str) -> float:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Real):
        raise InputError(f"{label} must be a number, got {value!r}", param=label)
    out = float(value)
    if not math.isfinite(out):
        raise InputError(f"{label} must be finite, got {value!r}", param=label)
    return out


def _int_param(value, label: str) -> int:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Integral):
        raise InputError(f"{label} must be an integer, got {value!r}", param=label)
    return int(value)


def _validate_name(name, label: str = "name") -> str:
    return validate_output_name(name, label)


def _validate_res_path(path, label: str) -> str:
    """A path for an ``ext_resource`` line: ``res://...`` or relative to the resource
    (:func:`mode8.godot_paths.check_ref`)."""
    return check_ref(path, param=label)


def _gd_str(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


# ---------------------------------------------------------------------------
# height field
# ---------------------------------------------------------------------------

def _rgba(im: Image.Image) -> np.ndarray:
    if not isinstance(im, Image.Image):
        raise TypeError(f"expected a PIL Image, got {type(im).__name__}")
    return np.asarray(im.convert("RGBA"))


def _parts_for(parts_arr, shape: tuple[int, int]) -> np.ndarray | None:
    if parts_arr is None:
        return None
    arr = np.asarray(parts_arr)
    if arr.ndim != 2 or arr.shape != shape:
        raise InputError(f"parts_arr shape {arr.shape} does not match sprite size {shape}", param="parts")
    return arr.astype(np.int32)


def _neighbor(arr: np.ndarray, dy: int, dx: int, fill) -> np.ndarray:
    """``out[y, x] = arr[y + dy, x + dx]`` with out-of-bounds positions set to `fill`."""
    h, w = arr.shape
    out = np.full_like(arr, fill)
    ys, yd = (slice(dy, h), slice(0, h - dy)) if dy >= 0 else (slice(0, h + dy), slice(-dy, h))
    xs, xd = (slice(dx, w), slice(0, w - dx)) if dx >= 0 else (slice(0, w + dx), slice(-dx, w))
    out[yd, xd] = arr[ys, xs]
    return out


def _edge_seeds(opaque: np.ndarray, parts: np.ndarray | None) -> np.ndarray:
    """Opaque pixels 4-adjacent to transparency, the image border, or a different part label."""
    seeds = np.zeros_like(opaque)
    for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        n_op = _neighbor(opaque, dy, dx, False)
        edge = ~n_op
        if parts is not None:
            edge |= _neighbor(parts, dy, dx, -1) != parts
        seeds |= opaque & edge
    return seeds


def _distance_to_seeds(seeds: np.ndarray, radius: int) -> np.ndarray:
    """Euclidean distance from every pixel to the nearest seed, capped at `radius` (+inf beyond).

    Small radii use an exact brute-force search over the disc of offsets; larger ones fall back to
    an iterative 3x3 chamfer relaxation (1 / sqrt(2) weights), which is plenty for a clamped bevel.
    """
    h, w = seeds.shape
    dist = np.where(seeds, 0.0, np.inf)
    if not seeds.any() or radius <= 0:
        return dist
    if radius <= _EXACT_EDT_MAX_RADIUS:
        for dy in range(-radius, radius + 1):
            for dx in range(-radius, radius + 1):
                d = math.hypot(dy, dx)
                if d == 0 or d > radius or abs(dy) >= h or abs(dx) >= w:
                    continue
                hit = _neighbor(seeds, dy, dx, False)
                np.minimum(dist, np.where(hit, d, np.inf), out=dist)
        return dist
    steps = ((-1, 0, 1.0), (1, 0, 1.0), (0, -1, 1.0), (0, 1, 1.0),
             (-1, -1, math.sqrt(2)), (-1, 1, math.sqrt(2)), (1, -1, math.sqrt(2)), (1, 1, math.sqrt(2)))
    for _ in range(radius + 1):
        prev = dist
        dist = prev.copy()
        for dy, dx, wgt in steps:
            np.minimum(dist, _neighbor(prev, dy, dx, np.inf) + wgt, out=dist)
        if np.array_equal(dist, prev):
            break
    return np.where(dist <= radius, dist, np.inf)


def _fill_luma(luma: np.ndarray, known: np.ndarray, region: np.ndarray, passes: int = 4) -> np.ndarray:
    """Fill unknown (e.g. black-outline) pixels in `region` from the mean of known 8-neighbours."""
    luma = np.where(known, luma, 0.0)
    known = known.copy()
    for _ in range(passes):
        todo = region & ~known
        if not todo.any():
            break
        acc = np.zeros_like(luma)
        cnt = np.zeros_like(luma)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dy == 0 and dx == 0:
                    continue
                k = _neighbor(known, dy, dx, False)
                acc += np.where(k, _neighbor(luma, dy, dx, 0.0), 0.0)
                cnt += k
        new = todo & (cnt > 0)
        luma[new] = acc[new] / cnt[new]
        known |= new
    rest = region & ~known
    if rest.any():
        luma[rest] = float(luma[known].mean()) if known.any() else 1.0
    return luma


def height_field(
    im: Image.Image,
    parts_arr: np.ndarray | None = None,
    bevel: float = 2.5,
    luma_weight: float = 0.25,
) -> np.ndarray:
    """Return a float32 ``(h, w)`` height map in ``[0, 1]`` (0 wherever ``alpha < 128``).

    Edge seeds are opaque pixels touching transparency or the image border and, when `parts_arr`
    (an ``(h, w)`` part-label array matching the sprite) is given, pixels touching a DIFFERENT part
    id, so every part gets its own bevel. With ``d = 1 + distance-to-nearest-seed`` clamped to
    ``[0, bevel]`` the shape is the hemisphere profile ``sqrt(1 - (1 - d / bevel) ** 2)``: the
    outer pixels curve down while the interior plateau stays at 1. `luma_weight` in ``[0, 1]``
    then modulates the height by the sprite's normalized luminance (``shape * (1 - w + w * luma)``);
    ``#000000`` outline pixels are ignored for luminance (filled from their neighbours) so the
    outline does not dig craters.
    """
    bevel = _finite(bevel, "bevel")
    if bevel <= 0 or bevel > _MAX_BEVEL:
        raise InputError(f"bevel must be in (0, {_MAX_BEVEL:g}], got {bevel!r}", param="bevel")
    luma_weight = _finite(luma_weight, "luma_weight")
    if not 0.0 <= luma_weight <= 1.0:
        raise InputError(f"luma_weight must be in [0, 1], got {luma_weight!r}", param="luma_weight")
    arr = _rgba(im)
    hgt, wid = arr.shape[:2]
    opaque = arr[..., 3] >= _ALPHA_OPAQUE
    parts = _parts_for(parts_arr, (hgt, wid))
    if not opaque.any():
        return np.zeros((hgt, wid), dtype=np.float32)

    seeds = _edge_seeds(opaque, parts)
    radius = int(math.ceil(bevel))
    dist = _distance_to_seeds(seeds, radius)
    d = np.clip(1.0 + dist, 0.0, bevel)
    d = np.where(np.isfinite(d), d, bevel)
    t = 1.0 - d / bevel
    shape = np.sqrt(np.clip(1.0 - t * t, 0.0, 1.0))

    if luma_weight > 0:
        rgb = arr[..., :3].astype(np.float64)
        luma = (0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]) / 255.0
        lit = opaque & (arr[..., :3].max(axis=-1) > 0)
        if lit.any():
            lo, hi = float(luma[lit].min()), float(luma[lit].max())
            norm = (luma - lo) / (hi - lo) if hi - lo > 1e-6 else np.full_like(luma, 1.0)
            norm = _fill_luma(np.clip(norm, 0.0, 1.0), lit, opaque)
        else:
            norm = np.ones_like(luma)
        shape = shape * (1.0 - luma_weight + luma_weight * norm)

    out = np.where(opaque, np.clip(shape, 0.0, 1.0), 0.0)
    return out.astype(np.float32)


# ---------------------------------------------------------------------------
# normal map
# ---------------------------------------------------------------------------

def _quantize_normals(nx: np.ndarray, ny: np.ndarray, nz: np.ndarray, levels: int):
    az = np.arctan2(ny, nx)
    step = 2.0 * math.pi / levels
    az = np.round(az / step) * step
    tilt = np.arccos(np.clip(nz, -1.0, 1.0))
    q = np.zeros_like(tilt)
    lower = -np.inf
    for upper, rep in _TILT_BANDS:
        q = np.where((tilt >= lower) & (tilt < upper), rep, q)
        lower = upper
    s = np.sin(q)
    return s * np.cos(az), s * np.sin(az), np.cos(q)


def auto_bevel(size: tuple[int, int]) -> float:
    """The ``bevel="auto"`` radius for a sprite of `size` (w, h): 1/8 of the short side, kept in
    ``[2.5, 8]``, so a 32 px sprite rounds over 4 px and a 64 px one over 8 px."""
    return float(min(8.0, max(2.5, min(int(size[0]), int(size[1])) / 8.0)))


def _resolve_bevel(bevel, size: tuple[int, int]) -> float:
    if isinstance(bevel, str):
        if bevel != "auto":
            raise InputError(f"bevel must be a number or 'auto', got {bevel!r}", param="bevel")
        return auto_bevel(size)
    bevel = _finite(bevel, "bevel")
    if bevel <= 0 or bevel > _MAX_BEVEL:
        raise InputError(f"bevel must be in (0, {_MAX_BEVEL:g}] or 'auto', got {bevel!r}", param="bevel")
    return bevel


def luma_relief(im: Image.Image, parts_arr: np.ndarray | None = None) -> np.ndarray:
    """Interior relief in ``[0, 1]`` from the artist's shading: the sprite's luminance normalized over
    its non-black opaque pixels (the ``#000000`` outline filled from its neighbours), averaged over
    each pixel's 3x3 neighbourhood within the silhouette (and within the same part). Lighter clusters
    stand higher, so their edges tilt and catch light; 0 outside the sprite."""
    arr = _rgba(im)
    hgt, wid = arr.shape[:2]
    opaque = arr[..., 3] >= _ALPHA_OPAQUE
    if not opaque.any():
        return np.zeros((hgt, wid), dtype=np.float64)
    parts = _parts_for(parts_arr, (hgt, wid))
    rgb = arr[..., :3].astype(np.float64)
    luma = (0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]) / 255.0
    lit = opaque & (arr[..., :3].max(axis=-1) > 0)
    if lit.any():
        lo, hi = float(luma[lit].min()), float(luma[lit].max())
        norm = (luma - lo) / (hi - lo) if hi - lo > 1e-6 else np.full_like(luma, 0.5)
        norm = _fill_luma(np.clip(norm, 0.0, 1.0), lit, opaque)
    else:
        norm = np.full_like(luma, 0.5)
    acc = np.zeros_like(norm)
    cnt = np.zeros_like(norm)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            ok = _neighbor(opaque, dy, dx, False)
            if parts is not None:
                ok &= _neighbor(parts, dy, dx, -1) == parts
            acc += np.where(ok, _neighbor(norm, dy, dx, 0.0), 0.0)
            cnt += ok
    return np.where(opaque, acc / np.maximum(cnt, 1), 0.0)


def normal_map_image(
    im: Image.Image,
    parts_arr: np.ndarray | None = None,
    bevel: float | str = "auto",
    strength: float = 2.0,
    levels: int = 8,
    luma_weight: float = 0.25,
    relief: float = 2.0,
) -> Image.Image:
    """Return an RGBA tangent-space normal map for `im` (see the module docstring for the convention).

    The height is :func:`height_field` (the silhouette dome, `bevel` px wide; ``"auto"`` sizes it from
    the sprite, :func:`auto_bevel`) plus `relief` times :func:`luma_relief` (the shading clusters, so
    the interior is not flat: lights move across armor plates, folds and features). Gradients are
    central differences where a neighbour only counts when it is opaque and (with `parts_arr`) in the
    same part; otherwise it reads as height 0, the profile's value just outside the silhouette, so
    borders and part seams bevel outward evenly. With ``gx = dh/dx`` (rightwards) and ``gy = dh/dy``
    (y pointing UP), the normal is ``normalize(-gx * strength, -gy * strength, 1)``. `levels > 0`
    snaps the azimuth to `levels` directions and the tilt to flat (0 deg) / mid (30 deg) / steep
    (55 deg) bands for chunky, readable pixel lighting; `levels = 0` keeps continuous normals.
    `relief = 0` restores the silhouette-only map. Transparent pixels are ``(128, 128, 255, 0)``;
    opaque ones have alpha 255.
    """
    bevel = _resolve_bevel(bevel, im.size if isinstance(im, Image.Image) else (0, 0))
    strength = _finite(strength, "strength")
    if strength < 0:
        raise InputError(f"strength must be >= 0, got {strength!r}", param="strength")
    levels = _int_param(levels, "levels")
    if levels < 0:
        raise InputError(f"levels must be >= 0, got {levels!r}", param="levels")
    relief = _finite(relief, "relief")
    if not 0.0 <= relief <= 8.0:
        raise InputError(f"relief must be in [0, 8], got {relief!r}", param="relief")

    arr = _rgba(im)
    hgt, wid = arr.shape[:2]
    opaque = arr[..., 3] >= _ALPHA_OPAQUE
    parts = _parts_for(parts_arr, (hgt, wid))
    h = height_field(im, parts_arr=parts_arr, bevel=bevel, luma_weight=luma_weight).astype(np.float64)
    if relief > 0:
        h = h + relief * luma_relief(im, parts_arr)

    def sample(dy: int, dx: int) -> np.ndarray:
        ok = _neighbor(opaque, dy, dx, False)
        if parts is not None:
            ok &= _neighbor(parts, dy, dx, -1) == parts
        return np.where(ok, _neighbor(h, dy, dx, 0.0), 0.0)

    gx = (sample(0, 1) - sample(0, -1)) * 0.5
    gy = (sample(-1, 0) - sample(1, 0)) * 0.5  # row - 1 is "up"
    nx = -gx * strength
    ny = -gy * strength
    nz = np.ones_like(nx)
    inv = 1.0 / np.sqrt(nx * nx + ny * ny + nz * nz)
    nx, ny, nz = nx * inv, ny * inv, nz * inv
    if levels > 0:
        nx, ny, nz = _quantize_normals(nx, ny, nz, levels)

    out = np.empty((hgt, wid, 4), dtype=np.uint8)
    n = np.stack([nx, ny, nz], axis=-1)
    n = np.where(np.abs(n) < 1e-9, 0.0, n)  # keep exactly-flat axes at 128, not 127
    out[..., :3] = np.clip(np.round((n * 0.5 + 0.5) * 255.0), 0, 255).astype(np.uint8)
    out[..., 3] = 255
    out[~opaque] = NEUTRAL_NORMAL
    return Image.fromarray(out, "RGBA")


def flat_normal_share(normal_map: Image.Image) -> float:
    """Share of opaque pixels whose normal is exactly flat ``(128, 128, 255)`` (0 for an empty map)."""
    n = np.asarray(normal_map.convert("RGBA"))
    opaque = n[..., 3] > 0
    if not opaque.any():
        return 0.0
    flat = (n[..., 0] == 128) & (n[..., 1] == 128) & (n[..., 2] == 255) & opaque
    return float(flat.sum() / opaque.sum())


# ---------------------------------------------------------------------------
# emission mask
# ---------------------------------------------------------------------------

def _parse_color(val, label: str = "emissive") -> RGB:
    if isinstance(val, str):
        m = _HEX_RE.fullmatch(val.strip())
        if not m:
            raise InputError(f"expected a #rrggbb color, got {val!r}", param=label)
        hx = m.group(1)
        return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
    if isinstance(val, (bytes, bytearray)) or not hasattr(val, "__iter__") or not hasattr(val, "__len__"):
        raise InputError(f"expected a #rrggbb color or an (r, g, b) tuple, got {val!r}", param=label)
    items = list(val)
    if len(items) != 3:
        raise InputError(f"expected exactly 3 color channels, got {len(items)}: {val!r}", param=label)
    out = []
    for ch in items:
        if isinstance(ch, (bool, np.bool_)) or not isinstance(ch, numbers.Integral) or not 0 <= int(ch) <= 255:
            raise InputError(f"color channels must be integers in 0..255, got {ch!r} in {val!r}", param=label)
        out.append(int(ch))
    return (out[0], out[1], out[2])


EMISSIVE_PRESETS = ("auto", "neon", "flame", "none")

# OKLab hue bands (degrees, ``atan2(b, a) % 360``) used by the presets.
_FLAME_HUE = (20.0, 115.0)  # warm fire / ember / gold
_FLAME_CORE_MIN_LIGHTNESS = 0.85  # "flame": near-white pixels touching the flame glow too (hot core)
_FOLIAGE_HUE = (115.0, 170.0)  # grass, leaves, moss
# A foliage-green hue only glows when it is acid-neon bright (e.g. #c4fc40, #39ff14), never when it
# is merely a sunlit leaf or grass highlight.
_FOLIAGE_MIN_CHROMA = 0.20
_FOLIAGE_MIN_LIGHTNESS = 0.85
COVERAGE_WARN = 0.25

_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")


def _is_rgb_triplet(val) -> bool:
    return (isinstance(val, tuple) or isinstance(val, list)) and len(val) == 3 and all(
        isinstance(c, numbers.Integral) and not isinstance(c, (bool, np.bool_)) for c in val)


def _split_tokens(spec, label: str) -> list:
    """Flatten a comma-separated string / list of strings and RGB tuples into raw tokens."""
    if isinstance(spec, str):
        return [t for t in (x.strip() for x in spec.split(",")) if t]
    if isinstance(spec, tuple) and _is_rgb_triplet(spec):
        return [spec]  # a bare (r, g, b) tuple is a single color
    if isinstance(spec, (list, tuple)):
        out: list = []
        for item in spec:
            if isinstance(item, str):
                out.extend(t for t in (x.strip() for x in item.split(",")) if t)
            else:
                out.append(item)
        return out
    raise InputError(f"{label} must be a comma-separated string or a list of tokens/colors, got {spec!r}", param=label)


def _hex(c: RGB) -> str:
    return "#%02x%02x%02x" % c


def parse_emissive(emissive) -> dict:
    """Normalize an `emissive` spec to ``{"presets": [...], "colors": [(r, g, b), ...]}``.

    Accepts a preset word from :data:`EMISSIVE_PRESETS` (``"auto"``, ``"neon"``, ``"flame"``,
    ``"none"``), ``#rrggbb`` colors, or any comma-separated string / list mixing presets, hex strings
    and ``(r, g, b)`` tuples (``"neon,#ffcc00"`` unions the neon preset with an exact color).
    ``"none"`` must stand alone. An already-parsed dict is validated and returned normalized.
    """
    if isinstance(emissive, dict):
        if set(emissive) - {"presets", "colors"}:
            raise InputError(f"unexpected emissive spec keys: {sorted(set(emissive) - {'presets', 'colors'})}", param="emissive")
        tokens = list(emissive.get("presets") or []) + [tuple(c) if not isinstance(c, str) else c
                                                          for c in (emissive.get("colors") or [])]
    else:
        tokens = _split_tokens(emissive, "emissive")
    if not tokens:
        raise InputError(f"emissive must name a preset {EMISSIVE_PRESETS} and/or one or more #rrggbb colors", param="emissive")
    presets: list[str] = []
    colors: list[RGB] = []
    for tok in tokens:
        if isinstance(tok, str):
            word = tok.strip().lower()
            if word in EMISSIVE_PRESETS:
                presets.append(word)
                continue
            if not _HEX_RE.fullmatch(tok.strip()) and _WORD_RE.fullmatch(tok.strip()):
                raise InputError(f"unknown emissive preset {tok!r}; expected one of {EMISSIVE_PRESETS} or a #rrggbb color", param="emissive")
        colors.append(_parse_color(tok))
    presets = list(dict.fromkeys(presets))
    colors = list(dict.fromkeys(colors))
    if "none" in presets and (len(presets) > 1 or colors):
        raise InputError("emissive 'none' cannot be combined with other presets or colors", param="emissive")
    return {"presets": presets, "colors": colors}


def _parse_exclude(exclude) -> list[RGB]:
    if exclude is None:
        return []
    tokens = _split_tokens(exclude, "emissive_exclude")
    return list(dict.fromkeys(_parse_color(t, "emissive_exclude") for t in tokens))


def _spec_label(spec: dict):
    """Report form of a parsed spec: ``"auto"`` / ``"neon"`` for a lone preset, a hex list for
    colors only, otherwise a mixed token list (presets first)."""
    presets, colors = spec["presets"], [_hex(c) for c in spec["colors"]]
    if len(presets) == 1 and not colors:
        return presets[0]
    if not presets:
        return colors
    return presets + colors


# `error.param` names for the emission gate as the CLI / MCP spell them (`--emissive-min-chroma`, ...).
_EMISSIVE_GATE_PARAMS = ("emissive_min_chroma", "emissive_min_lightness")


def _check_gate(min_chroma, min_lightness, names: tuple[str, str] = ("min_chroma", "min_lightness")) -> tuple[float, float]:
    min_chroma = _finite(min_chroma, names[0])
    min_lightness = _finite(min_lightness, names[1])
    if min_chroma < 0:
        raise InputError(f"min_chroma must be >= 0, got {min_chroma!r}", param=names[0])
    if not 0.0 <= min_lightness <= 1.0:
        raise InputError(f"min_lightness must be in [0, 1], got {min_lightness!r}", param=names[1])
    return min_chroma, min_lightness


def _color_match(rgb: np.ndarray, colors: list[RGB]) -> np.ndarray:
    packed = (rgb[..., 0].astype(np.int32) << 16) | (rgb[..., 1].astype(np.int32) << 8) | rgb[..., 2]
    keys = np.array([(r << 16) | (g << 8) | b for r, g, b in colors], dtype=np.int32)
    return np.isin(packed, keys)


def _preset_gate(lab: np.ndarray, preset: str, min_chroma: float, min_lightness: float) -> np.ndarray:
    L = lab[:, 0]
    chroma = np.hypot(lab[:, 1], lab[:, 2])
    hue = np.degrees(np.arctan2(lab[:, 2], lab[:, 1])) % 360.0
    base = (chroma >= min_chroma) & (L >= min_lightness)
    flame_band = (hue >= _FLAME_HUE[0]) & (hue <= _FLAME_HUE[1])
    if preset == "flame":
        return base & flame_band
    foliage = (hue >= _FOLIAGE_HUE[0]) & (hue <= _FOLIAGE_HUE[1])
    acid = (chroma >= max(min_chroma, _FOLIAGE_MIN_CHROMA)) & (L >= max(min_lightness, _FOLIAGE_MIN_LIGHTNESS))
    auto = base & (~foliage | acid)
    if preset == "neon":
        return auto & ~flame_band
    return auto


#: Preset-detected emissive regions smaller than this many pixels (8-connected) are dropped: a lone
#: highlight pixel on armor is not a light source.
MIN_EMISSIVE_AREA = 4


def _drop_small_components(mask: np.ndarray, min_area: int) -> np.ndarray:
    """`mask` without its 8-connected components of fewer than `min_area` pixels."""
    if min_area <= 1 or not mask.any():
        return mask
    hgt, wid = mask.shape
    seen = np.zeros_like(mask)
    keep = mask.copy()
    for y0, x0 in zip(*np.nonzero(mask)):
        if seen[y0, x0]:
            continue
        stack = [(int(y0), int(x0))]
        seen[y0, x0] = True
        comp = []
        while stack:
            y, x = stack.pop()
            comp.append((y, x))
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < hgt and 0 <= nx < wid and mask[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
        if len(comp) < min_area:
            ys, xs = zip(*comp)
            keep[list(ys), list(xs)] = False
    return keep


# ``auto`` keeps only components that look like light sources (round 2): bright, not the lit side of a
# larger surface of the same material, not most of the sprite, and either glowing into darker tones of
# their own hue or standing at the silhouette (a flame, a lamp) rather than inlaid in another material.
#: OKLab lightness an ``auto`` light source's brightest pixel must reach (its mean may be 0.1 lower; the
#: gate's `min_lightness` still applies to every pixel).
AUTO_MIN_LIGHTNESS = 0.68
#: ... lowered to this for neon-saturated colors (chroma at least AUTO_NEON_CHROMA: hot pink, laser red).
AUTO_NEON_MIN_LIGHTNESS = 0.60
AUTO_NEON_CHROMA = 0.19
#: A component whose same-hue surface is this many times its size is that surface's highlight.
AUTO_MAX_SURFACE_RATIO = 3.5
#: A component covering more of the sprite's opaque pixels than this is a body, not a light.
AUTO_MAX_COVERAGE = 0.35
#: A warm component inlaid in another material (no glow of its own hue around it, not at the silhouette)
#: is a light only when it is at least this saturated, not gold trim or a buckle.
AUTO_INLAY_MIN_CHROMA = 0.165
#: Hue window (degrees) and minimum chroma of "the same material" around a component.
_SAME_HUE = 40.0
_SAME_MIN_CHROMA = 0.05


def _components(mask: np.ndarray, hue: np.ndarray | None = None, max_dh: float = 60.0) -> list[np.ndarray]:
    """8-connected components of `mask` as boolean masks; with `hue` (degrees per pixel) two
    neighbours only connect when their hues are within `max_dh` (a lime cross next to a purple
    highlight are two components)."""
    hgt, wid = mask.shape
    seen = np.zeros_like(mask)
    out = []
    for y0, x0 in zip(*np.nonzero(mask)):
        if seen[y0, x0]:
            continue
        comp = np.zeros_like(mask)
        stack = [(int(y0), int(x0))]
        seen[y0, x0] = comp[y0, x0] = True
        while stack:
            y, x = stack.pop()
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < hgt and 0 <= nx < wid and mask[ny, nx] and not seen[ny, nx]:
                        if hue is not None and abs((hue[ny, nx] - hue[y, x] + 180.0) % 360.0 - 180.0) > max_dh:
                            continue
                        seen[ny, nx] = comp[ny, nx] = True
                        stack.append((ny, nx))
        out.append(comp)
    return out


def _dilate(mask: np.ndarray) -> np.ndarray:
    out = mask.copy()
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dy or dx:
                out |= _neighbor(mask, dy, dx, False)
    return out


def light_source_report(arr: np.ndarray, comp: np.ndarray) -> dict:
    """Why an ``auto`` emissive candidate component is (not) a light source.

    Returns ``{"lightness", "coverage", "surface_ratio", "halo", "edge", "lit_from", "light"}``:

    * `lightness`: mean OKLab L of the component (`peak`: its lightest pixel);
    * `coverage`: its share of the sprite's opaque pixels;
    * `surface_ratio`: the same-material surface it sits on (grown through neighbouring pixels within
      40 degrees of its hue and of similar chroma) over its own size;
    * `halo`: share of its outer ring that is darker glow of its own material (any darker warm tone
      around a warm component: a flame's yellow core inside its orange and red tongues);
    * `edge`: share of its ring that is transparent or ``#000000`` (it stands at the silhouette);
    * `lit_from`: how far its lightest pixels sit toward the top-left (the light every Mode 8 sprite
      is shaded from) relative to its size: a large component (24 px or more) above 0.15, or one
      covering most of the sprite above 0.12, is a lit surface, not an emitter;
    * `light`: the verdict. A light's lightest pixel reaches :data:`AUTO_MIN_LIGHTNESS`
      (:data:`AUTO_NEON_MIN_LIGHTNESS` when neon-saturated) and its mean is at most 0.1 below; is under
      :data:`AUTO_MAX_SURFACE_RATIO` of its surface (else it is that surface's highlight); covers at
      most :data:`AUTO_MAX_COVERAGE` of the sprite unless it is evenly or centrally bright (a slime or
      a coin lit from the top-left is a body; a flat lamp or an orb is a light); and has a glow
      (halo >= 0.25), stands at the silhouette (edge >= 0.1), is a cool hue (neon, energy, magic) or
      is neon-saturated (:data:`AUTO_INLAY_MIN_CHROMA`): warm trim inlaid in armor is gold, not fire.
    """
    return _light_source(_light_fields(arr), comp, fast=False)


def _light_fields(arr: np.ndarray) -> dict:
    """The per-image values :func:`light_source_report` reads (computed once per image, not per component)."""
    rgb = arr[..., :3]
    solid = (arr[..., 3] >= _ALPHA_OPAQUE) & (rgb.max(axis=-1) > 0)
    lab = np.zeros(rgb.shape, dtype=float)
    lab[solid] = _rgb_to_oklab(rgb[solid])
    return {"solid": solid, "L": lab[..., 0], "C": np.hypot(lab[..., 1], lab[..., 2]),
            "H": np.degrees(np.arctan2(lab[..., 2], lab[..., 1])) % 360.0,
            "opaque": int((arr[..., 3] >= _ALPHA_OPAQUE).sum())}


def _light_source(f: dict, comp: np.ndarray, fast: bool) -> dict:
    """:func:`light_source_report` on precomputed fields. With `fast`, the floods stop as soon as the verdict is
    known (a surface over :data:`AUTO_MAX_SURFACE_RATIO`, a glow body over 4x the component) and a component that
    cannot reach the lightness floor returns at once: same verdict, partial numbers (``_keep_light_sources``)."""
    solid, L, C, H = f["solid"], f["L"], f["C"], f["H"]
    rad = np.radians(H[comp])
    hue = float(np.degrees(np.arctan2(np.sin(rad).mean(), np.cos(rad).mean())) % 360.0)
    chroma = float(C[comp].mean())
    lit = float(L[comp].mean())
    floor = AUTO_NEON_MIN_LIGHTNESS if chroma >= AUTO_NEON_CHROMA else AUTO_MIN_LIGHTNESS
    peak = float(L[comp].max())
    if fast and not (peak >= floor and lit >= floor - 0.1):
        return {"light": False}
    same = (solid & (np.abs((H - hue + 180.0) % 360.0 - 180.0) < _SAME_HUE) & (C >= _SAME_MIN_CHROMA)
            & (np.abs(np.log((C + 0.02) / (chroma + 0.02))) < 0.7))
    ring = _dilate(comp) & ~comp
    warm = _FLAME_HUE[0] <= hue <= _FLAME_HUE[1]
    # A flame's glow spans its whole warm ramp (a yellow core inside orange and red tongues).
    glow = (solid & (C >= _SAME_MIN_CHROMA) & (L >= 0.45) & (H >= _FLAME_HUE[0] - 15.0) & (H <= _FLAME_HUE[1])) if warm else same
    halo = float((ring & glow & (L < lit)).sum()) / max(1, int(ring.sum()))
    if warm and halo > 0:
        # ... but only when that glow is the flame's own body, not a cloth surface carrying an emblem:
        body = comp.copy()
        limit = 4 * int(comp.sum())
        while True:
            grown = (_dilate(body) & glow & (L < lit)) | body
            if int(grown.sum()) == int(body.sum()) or (fast and int(grown.sum()) > limit):
                body = grown
                break
            body = grown
        # A flame stands at the silhouette (its tongues within 2 px of the background, past the outline).
        if int(body.sum()) > 4 * int(comp.sum()) or not (_dilate(_dilate(body)) & ~solid).any():
            halo = 0.0
    edge = float((ring & ~solid).sum()) / max(1, int(ring.sum()))
    surface = comp.copy()
    area = int(comp.sum())
    while True:
        grown = _dilate(surface) & same
        grown |= surface
        if int(grown.sum()) == int(surface.sum()):
            break
        surface = grown
        if fast and int(surface.sum()) >= AUTO_MAX_SURFACE_RATIO * area:
            break  # already too big a surface for a light: the verdict is known
    opaque = f["opaque"]
    ratio = int(surface.sum()) / max(1, area)
    coverage = area / max(1, opaque)
    ys, xs = np.nonzero(comp)
    w = L[comp] - float(L[comp].min())
    lit_from = 0.0
    if w.sum() > 1e-9:
        size = max(int(np.ptp(xs)), int(np.ptp(ys)), 1)
        lit_from = -(((xs * w).sum() / w.sum() - xs.mean()) + ((ys * w).sum() / w.sum() - ys.mean())) / size
    light = (peak >= floor and lit >= floor - 0.1 and ratio < AUTO_MAX_SURFACE_RATIO
             and (coverage <= AUTO_MAX_COVERAGE or lit_from <= 0.12)
             and (area < 24 or lit_from <= 0.15)
             and (halo >= 0.25 or edge >= 0.1 or not warm or chroma >= AUTO_INLAY_MIN_CHROMA))
    return {"lightness": round(lit, 4), "peak": round(peak, 4), "coverage": round(coverage, 4), "surface_ratio": round(ratio, 2),
            "halo": round(halo, 3), "edge": round(edge, 3), "lit_from": round(float(lit_from), 3),
            "light": bool(light)}


def _keep_light_sources(arr: np.ndarray, mask: np.ndarray) -> np.ndarray:
    keep = np.zeros_like(mask)
    hue = np.zeros(mask.shape)
    if mask.any():
        lab = _rgb_to_oklab(arr[..., :3][mask])
        hue[mask] = np.degrees(np.arctan2(lab[:, 2], lab[:, 1])) % 360.0
    fields = _light_fields(arr) if mask.any() else None
    for comp in _components(mask, hue):
        if _light_source(fields, comp, fast=True)["light"]:
            keep |= comp
    return keep


def _emissive_mask(arr: np.ndarray, emissive, min_chroma: float, min_lightness: float, exclude=None,
                   min_area: int = MIN_EMISSIVE_AREA) -> np.ndarray:
    opaque = arr[..., 3] >= _ALPHA_OPAQUE
    rgb = arr[..., :3]
    spec = parse_emissive(emissive)
    excl = _parse_exclude(exclude)
    mask = np.zeros(opaque.shape, dtype=bool)
    presets = [p for p in spec["presets"] if p != "none"]
    if presets:
        cand = opaque & (rgb.max(axis=-1) > 0)  # the #000000 outline never glows under a preset
        if cand.any():
            lab = _rgb_to_oklab(rgb[cand])
            hit = np.zeros(lab.shape[0], dtype=bool)
            for preset in presets:
                if preset != "auto":
                    hit |= _preset_gate(lab, preset, min_chroma, min_lightness)
            mask[cand] = hit
            if "auto" in presets:
                auto = np.zeros_like(mask)
                auto[cand] = _preset_gate(lab, "auto", min_chroma, min_lightness)
                auto = _drop_small_components(auto, int(min_area))
                mask |= _keep_light_sources(arr, auto)
            if "flame" in presets and mask.any():
                # A flame's white-hot core has almost no chroma: grow the flame into the very light,
                # near-neutral pixels touching it (8-connected), so the whole flame glows.
                core = np.zeros_like(mask)
                c_core = np.hypot(lab[:, 1], lab[:, 2])
                h_core = np.degrees(np.arctan2(lab[:, 2], lab[:, 1])) % 360.0
                warm = (h_core >= _FLAME_HUE[0]) & (h_core <= _FLAME_HUE[1])
                core[cand] = (lab[:, 0] >= _FLAME_CORE_MIN_LIGHTNESS) & (c_core < min_chroma) & (warm | (c_core < 0.01))
                for _ in range(max(arr.shape[:2])):
                    grow = np.zeros_like(mask)
                    for dy in (-1, 0, 1):
                        for dx in (-1, 0, 1):
                            grow |= _neighbor(mask, dy, dx, False)
                    new = core & grow & ~mask
                    if not new.any():
                        break
                    mask |= new
            mask = _drop_small_components(mask, int(min_area))
    if spec["colors"]:
        mask |= opaque & _color_match(rgb, spec["colors"])
    if excl:
        mask &= ~_color_match(rgb, excl)
    return mask


def emission_mask_image(
    im: Image.Image,
    emissive: str | list = "auto",
    min_chroma: float = 0.13,
    min_lightness: float = 0.58,
    exclude: list[str | tuple] | str | None = None,
    min_area: int = MIN_EMISSIVE_AREA,
) -> Image.Image:
    """Return an RGBA emission mask: emissive pixels keep their RGB at alpha 255, the rest is ``(0, 0, 0, 0)``.

    Presets work on opaque, non-black pixels in OKLab (lightness ``L``, chroma ``C = hypot(a, b)``,
    hue ``H = atan2(b, a)`` in degrees); the base gate is ``C >= min_chroma`` and ``L >= min_lightness``:

    * ``"auto"`` -- the base gate, except foliage-green hues (115..170 deg) must also reach
      ``C >= 0.20`` and ``L >= 0.85``, so grass and leaf highlights stay dark while acid/neon greens glow;
    * ``"flame"`` -- the base gate restricted to warm fire/gold hues (20..115 deg), grown into the
      warm near-white (``L >= 0.85``, ``C < min_chroma``, warm hue or pure white) pixels touching it:
      a flame's white-hot core;
    * ``"neon"`` -- ``"auto"`` minus the flame band (cyan, magenta, acid green, violet...);
    * ``"none"`` -- nothing glows.

    Exact ``#rrggbb`` / ``(r, g, b)`` colors in `emissive` (alone or mixed with presets, e.g.
    ``"neon,#ffcc00"``) are always unioned in; colors in `exclude` are always removed. Preset-detected
    regions under `min_area` pixels (8-connected, default :data:`MIN_EMISSIVE_AREA`) are dropped, so
    stray highlight pixels do not glow; explicit colors are kept whatever their size.
    """
    min_chroma, min_lightness = _check_gate(min_chroma, min_lightness)
    arr = _rgba(im)
    mask = _emissive_mask(arr, emissive, min_chroma, min_lightness, exclude, min_area=_int_param(min_area, "min_area"))
    out = np.zeros_like(arr)
    out[mask, :3] = arr[mask, :3]
    out[mask, 3] = 255
    return Image.fromarray(out, "RGBA")


def _coverage_warning(label: str, coverage: float) -> str:
    return (f"emission_coverage_high: {coverage:.0%} of the opaque pixels in {label} are emissive "
            f"(> {COVERAGE_WARN:.0%}); try emissive='neon' or 'flame', an exclude color list, "
            "or a higher min_chroma / min_lightness")


# ---------------------------------------------------------------------------
# Godot 4 resources
# ---------------------------------------------------------------------------

def build_godot_canvas_texture(diffuse_res_path: str, normal_res_path: str) -> str:
    """Godot 4 ``CanvasTexture`` `.tres` pairing a diffuse and a normal texture with nearest filtering.

    Use it as the texture of a ``Sprite2D`` (or an ``AtlasTexture``'s atlas) and add a
    ``PointLight2D`` / ``DirectionalLight2D`` to light the sprite per pixel.
    """
    _validate_res_path(diffuse_res_path, "diffuse_res_path")
    _validate_res_path(normal_res_path, "normal_res_path")
    return "\n".join([
        '[gd_resource type="CanvasTexture" load_steps=3 format=3]',
        "",
        f'[ext_resource type="Texture2D" path="{_gd_str(diffuse_res_path)}" id="1_diffuse"]',
        f'[ext_resource type="Texture2D" path="{_gd_str(normal_res_path)}" id="2_normal"]',
        "",
        "[resource]",
        'diffuse_texture = ExtResource("1_diffuse")',
        'normal_texture = ExtResource("2_normal")',
        "texture_filter = 1",
        "",
    ])


def build_godot_emission_shader() -> str:
    """Godot 4 additive ``canvas_item`` shader that adds `emission_tex` (sampled at ``UV``) as glow.

    Put it on an overlay sprite drawn with the same texture/frames as the lit sprite (the emission
    atlas is aligned with the diffuse atlas, so ``UV`` addresses the same texel).
    """
    return """shader_type canvas_item;
render_mode unshaded, blend_add;

// Mode 8 emission overlay: emission_tex is aligned pixel-for-pixel with the sprite's diffuse
// texture/atlas; non-emissive texels are fully transparent and add nothing.
uniform sampler2D emission_tex : filter_nearest;
uniform float glow_strength : hint_range(0.0, 4.0) = 1.2;

// In fragment() COLOR starts as texture(TEXTURE, UV) * modulate, so multiplying by it would dim
// the glow by the diffuse texel; capture the vertex color (modulate / self_modulate) instead.
varying vec4 v_modulate;

void vertex() {
	v_modulate = COLOR;
}

void fragment() {
	vec4 em = texture(emission_tex, UV);
	COLOR = vec4(em.rgb * glow_strength * v_modulate.rgb, em.a * v_modulate.a);
}
"""


def build_godot_emission_material(shader_res_path: str, emission_res_path: str, glow_strength: float = 1.2) -> str:
    """Godot 4 ``ShaderMaterial`` `.tres` wiring the emission shader to its emission texture."""
    _validate_res_path(shader_res_path, "shader_res_path")
    _validate_res_path(emission_res_path, "emission_res_path")
    glow = _finite(glow_strength, "glow_strength")
    if not 0.0 <= glow <= 4.0:
        raise InputError(f"glow_strength must be in [0, 4], got {glow_strength!r}", param="glow_strength")
    return "\n".join([
        '[gd_resource type="ShaderMaterial" load_steps=3 format=3]',
        "",
        f'[ext_resource type="Shader" path="{_gd_str(shader_res_path)}" id="1_shader"]',
        f'[ext_resource type="Texture2D" path="{_gd_str(emission_res_path)}" id="2_emission"]',
        "",
        "[resource]",
        'shader = ExtResource("1_shader")',
        'shader_parameter/emission_tex = ExtResource("2_emission")',
        f"shader_parameter/glow_strength = {round(glow, 4)!r}",
        "",
    ])


# ---------------------------------------------------------------------------
# batch / atlas export
# ---------------------------------------------------------------------------

def _is_generated_map(path: str) -> bool:
    stem = os.path.splitext(os.path.basename(path))[0]
    return stem.endswith("_n") or stem.endswith("_e")


def _collect_pngs(inputs, out_dir: str | None = None) -> list[str]:
    """Expand `inputs` into PNG paths. When a scanned directory *is* `out_dir`, previously generated
    ``*_n.png`` / ``*_e.png`` maps are skipped so re-running into the same folder never treats them
    as sprites (or collides with their own outputs)."""
    items = [inputs] if isinstance(inputs, (str, os.PathLike)) else list(inputs or [])
    out_real = os.path.realpath(os.fspath(out_dir)) if out_dir is not None else None
    paths: list[str] = []
    for raw in items:
        p = os.fspath(raw)
        if os.path.isdir(p):
            found = sorted(glob.glob(os.path.join(glob.escape(p), "*.png")))
            if out_real is not None and os.path.realpath(p) == out_real:
                found = [f for f in found if not _is_generated_map(f)]
            paths.extend(found)
        elif os.path.isfile(p):
            paths.append(p)
        else:
            raise NotFoundError(f"input not found: {p}", path=p)
    if not paths:
        raise NotFoundError("no PNG sprites found to build lighting maps from")
    seen: dict[str, str] = {}
    for p in paths:
        seen.setdefault(os.path.realpath(p), p)
    return list(seen.values())


def _load_parts(parts_path: str | None) -> np.ndarray | None:
    if parts_path is None:
        return None
    from .parts import parts_array

    if not os.path.isfile(parts_path):
        raise NotFoundError(f"part map not found: {parts_path}", path=str(parts_path))
    return parts_array(parts_path)


def _check_params(bevel, strength, levels) -> tuple[float | str, float, int]:
    if isinstance(bevel, str):
        if bevel != "auto":
            raise InputError(f"bevel must be a number or 'auto', got {bevel!r}", param="bevel")
    else:
        bevel = _finite(bevel, "bevel")
        if bevel <= 0 or bevel > _MAX_BEVEL:
            raise InputError(f"bevel must be in (0, {_MAX_BEVEL:g}] or 'auto', got {bevel!r}", param="bevel")
    strength = _finite(strength, "strength")
    if strength < 0:
        raise InputError(f"strength must be >= 0, got {strength!r}", param="strength")
    levels = _int_param(levels, "levels")
    if levels < 0:
        raise InputError(f"levels must be >= 0, got {levels!r}", param="levels")
    return bevel, strength, levels


def _check_collisions(outputs: list[str], protected: list[str]) -> None:
    real_out: dict[str, str] = {}
    for p in outputs:
        rp = os.path.realpath(p)
        if rp in real_out:
            raise InputError(f"output collision: {p} would be written twice (duplicate sprite stems?)", param="inputs")
        real_out[rp] = p
    for p in protected:
        rp = os.path.realpath(p)
        if rp in real_out:
            raise InputError(f"refusing to overwrite input {p} with a generated map", param="out_dir")


def generate_lighting_maps(
    inputs: str | list[str],
    out_dir: str,
    parts: str | None = None,
    bevel: float | str = "auto",
    strength: float = 2.0,
    levels: int = 8,
    emissive: str | list = "auto",
    name: str | None = None,
    emissive_min_chroma: float = 0.13,
    emissive_min_lightness: float = 0.58,
    emissive_exclude: str | list | None = None,
    relief: float = 2.0,
) -> dict:
    """Write ``<stem>_n.png`` (normal map) and ``<stem>_e.png`` (emission mask) for every input PNG.

    `inputs` is a PNG, a directory of PNGs or a list of either. With `name` the output base name
    is `name` itself when the inputs resolve to exactly one sprite (``<name>_n.png`` /
    ``<name>_e.png``) and ``<name>_<stem>`` per sprite when they resolve to several
    (``<name>_<stem>_n.png`` / ``<name>_<stem>_e.png``). `parts` is an optional part-label map PNG
    (same size as each sprite) for per-part bevels. `emissive` / `emissive_min_chroma` /
    `emissive_min_lightness` / `emissive_exclude` are passed to :func:`emission_mask_image`. Every output path is checked against the
    other outputs and all inputs before anything is written. Returns a JSON-friendly report with
    ``emissive_coverage`` (emissive / opaque pixels) and ``warnings`` (``emission_coverage_high: ...``
    for any sprite whose coverage exceeds 25%).
    """
    parts_path, exclude = parts, emissive_exclude
    bevel, strength, levels = _check_params(bevel, strength, levels)
    if name is not None:
        _validate_name(name)
    spec = parse_emissive(emissive)
    min_chroma, min_lightness = _check_gate(emissive_min_chroma, emissive_min_lightness, _EMISSIVE_GATE_PARAMS)
    excl = _parse_exclude(exclude)
    paths = _collect_pngs(inputs, out_dir)
    parts = _load_parts(parts_path)

    plan = []
    for p in paths:
        stem = os.path.splitext(os.path.basename(p))[0]
        base = stem if not name else name if len(paths) == 1 else f"{name}_{stem}"
        plan.append((p, os.path.join(out_dir, f"{base}_n.png"), os.path.join(out_dir, f"{base}_e.png")))
    outputs = [o for _, n, e in plan for o in (n, e)]
    _check_collisions(outputs, paths + ([parts_path] if parts_path else []))

    images = []
    for p, _, _ in plan:
        with Image.open(p) as src:
            im = src.convert("RGBA")
        if parts is not None and parts.shape != (im.height, im.width):
            raise InputError(f"parts map size {parts.shape[1]}x{parts.shape[0]} does not match {p} ({im.width}x{im.height})", param="parts")
        images.append(im)

    os.makedirs(out_dir, exist_ok=True)
    report: dict = {
        "out_dir": out_dir,
        "count": len(plan),
        "files": [],
        "normal_files": [],
        "emission_files": [],
        "emissive_pixels": 0,
        "bevel": bevel,
        "strength": strength,
        "levels": levels,
        "relief": relief,
        "emissive": _spec_label(spec),
        "emissive_min_chroma": min_chroma,
        "emissive_min_lightness": min_lightness,
        "emissive_exclude": [_hex(c) for c in excl],
        "emissive_coverage": 0.0,
        "warnings": [],
        "parts": parts_path,
        "maps": [],
    }
    opaque_total = 0
    for (src, n_path, e_path), im in zip(plan, images):
        nmap = normal_map_image(im, parts_arr=parts, bevel=bevel, strength=strength, levels=levels, relief=relief)
        emap = emission_mask_image(im, emissive=spec, min_chroma=min_chroma, min_lightness=min_lightness, exclude=excl)
        _fsio.save_image(n_path, nmap)
        _fsio.save_image(e_path, emap)
        count = int((np.asarray(emap)[..., 3] > 0).sum())
        opaque = int((np.asarray(im)[..., 3] >= _ALPHA_OPAQUE).sum())
        coverage = round(count / max(1, opaque), 4)
        opaque_total += opaque
        report["files"] += [n_path, e_path]
        report["normal_files"].append(n_path)
        report["emission_files"].append(e_path)
        report["emissive_pixels"] += count
        report["maps"].append({"input": src, "normal": n_path, "emission": e_path, "emissive_pixels": count,
                               "emissive_coverage": coverage})
        if coverage > COVERAGE_WARN:
            report["warnings"].append(_coverage_warning(os.path.basename(src), coverage))
    report["emissive_coverage"] = round(report["emissive_pixels"] / max(1, opaque_total), 4)
    return report


def _extrude_rects(atlas: np.ndarray, rects, extrude: int) -> None:
    """Repeat each `(x, y, w, h)` rect's edge pixels `extrude` px around it, in place (the atlas was
    packed with ``extrude``, so the lighting maps line up with the diffuse atlas's borders too)."""
    if extrude <= 0:
        return
    ah, aw = atlas.shape[:2]
    for x, y, w, h in rects:
        block = np.pad(atlas[y:y + h, x:x + w], ((extrude, extrude), (extrude, extrude), (0, 0)), mode="edge")
        y0, x0 = y - extrude, x - extrude
        sy, sx = max(0, -y0), max(0, -x0)
        ey, ex = min(block.shape[0], ah - y0), min(block.shape[1], aw - x0)
        atlas[y0 + sy:y0 + ey, x0 + sx:x0 + ex] = block[sy:ey, sx:ex]


def export_lighting_maps_for_atlas(
    frames: dict[str, Image.Image],
    meta: dict,
    out_dir: str,
    name: str = "sprite",
    godot_res_prefix: str | None = None,
    parts_path: str | None = None,
    bevel: float | str = "auto",
    strength: float = 2.0,
    levels: int = 8,
    emissive: str | list = "auto",
    emit_normal: bool = True,
    emit_emission: bool = True,
    min_chroma: float = 0.13,
    min_lightness: float = 0.58,
    exclude: str | list | None = None,
    relief: float = 2.0,
) -> dict:
    """Write normal/emission atlases aligned pixel-for-pixel with a :func:`mode8.export.pack_atlas` atlas.

    Each frame's maps are placed at its exact ``meta["frames"][fname]["frame"]`` rect on an atlas of
    ``meta["meta"]["size"]``. `emit_normal` writes ``<name>_atlas_n.png`` + ``<name>_lit.tres`` (a
    ``CanvasTexture`` pairing ``<prefix>/<name>_atlas.png`` with ``<prefix>/<name>_atlas_n.png``);
    `emit_emission` writes ``<name>_atlas_e.png``, ``<name>_emission.gdshader`` and
    ``<name>_emission.tres``. `parts_path` may be atlas-sized (cropped per frame) or frame-sized.
    `emissive` / `min_chroma` / `min_lightness` / `exclude` are passed to :func:`emission_mask_image`;
    the report carries ``emissive_coverage`` (emissive / opaque frame pixels) and ``warnings``.
    """
    _validate_name(name)
    prefix = normalize_prefix(godot_res_prefix)
    bevel, strength, levels = _check_params(bevel, strength, levels)
    spec = parse_emissive(emissive)
    min_chroma, min_lightness = _check_gate(min_chroma, min_lightness, _EMISSIVE_GATE_PARAMS)
    excl = _parse_exclude(exclude)
    if not isinstance(meta, dict) or not isinstance(meta.get("frames"), dict) or not meta["frames"]:
        raise InputError("meta has no frames")
    try:
        aw, ah = int(meta["meta"]["size"]["w"]), int(meta["meta"]["size"]["h"])
    except (KeyError, TypeError, ValueError) as exc:
        raise InputError("meta['meta']['size'] must hold integer 'w' and 'h'") from exc
    if aw <= 0 or ah <= 0:
        raise InputError(f"invalid atlas size {aw}x{ah}")
    parts = _load_parts(parts_path)

    placed = []
    for fname, fm in meta["frames"].items():
        if fname not in frames:
            raise InputError(f"frame {fname!r} in meta is missing from frames")
        r = fm["frame"]
        x, y, w, h = (int(r[k]) for k in ("x", "y", "w", "h"))
        im = frames[fname].convert("RGBA")
        if im.size != (w, h):
            raise InputError(f"frame {fname!r} is {im.width}x{im.height} but its atlas rect is {w}x{h}")
        if x < 0 or y < 0 or x + w > aw or y + h > ah:
            raise InputError(f"frame {fname!r} rect {x},{y},{w},{h} lies outside the {aw}x{ah} atlas")
        if parts is None:
            fparts = None
        elif parts.shape == (ah, aw):
            fparts = parts[y : y + h, x : x + w]
        elif parts.shape == (h, w):
            fparts = parts
        else:
            raise InputError(f"parts map size {parts.shape[1]}x{parts.shape[0]} matches neither the atlas nor frame {fname!r}", param="parts")
        placed.append((fname, im, (x, y, w, h), fparts))

    paths = {
        "normal_atlas": os.path.join(out_dir, f"{name}_atlas_n.png"),
        "canvas_texture": os.path.join(out_dir, f"{name}_lit.tres"),
        "emission_atlas": os.path.join(out_dir, f"{name}_atlas_e.png"),
        "emission_shader": os.path.join(out_dir, f"{name}_emission.gdshader"),
        "emission_material": os.path.join(out_dir, f"{name}_emission.tres"),
    }
    wanted = (["normal_atlas", "canvas_texture"] if emit_normal else []) + (
        ["emission_atlas", "emission_shader", "emission_material"] if emit_emission else [])
    if not wanted:
        raise InputError("nothing to export: enable emit_normal and/or emit_emission")
    if parts_path:
        _check_collisions([paths[k] for k in wanted], [parts_path])

    os.makedirs(out_dir, exist_ok=True)
    report: dict = {
        "name": name,
        "out_dir": out_dir,
        "atlas_size": [aw, ah],
        "frames": len(placed),
        "files": [],
        "emissive_pixels": 0,
        "bevel": bevel,
        "strength": strength,
        "levels": levels,
        "relief": relief,
        "emissive": _spec_label(spec),
        "emissive_min_chroma": min_chroma,
        "emissive_min_lightness": min_lightness,
        "emissive_exclude": [_hex(c) for c in excl],
        "emissive_coverage": 0.0,
        "warnings": [],
    }
    def ref(path: str, referrer: str) -> str:
        return godot_ref(path, referrer=referrer, prefix=prefix, root=out_dir)

    diffuse_png = os.path.join(out_dir, f"{name}_atlas.png")
    extrude = int((meta.get("meta") or {}).get("extrude") or 0)

    if emit_normal:
        n_atlas = np.zeros((ah, aw, 4), dtype=np.uint8)
        n_atlas[...] = NEUTRAL_NORMAL
        for _, im, (x, y, w, h), fparts in placed:
            n_atlas[y : y + h, x : x + w] = np.asarray(
                normal_map_image(im, parts_arr=fparts, bevel=bevel, strength=strength, levels=levels, relief=relief))
        _extrude_rects(n_atlas, [r for _, _, r, _ in placed], extrude)
        _fsio.save_image(paths["normal_atlas"], Image.fromarray(n_atlas, "RGBA"))
        diffuse_res = ref(diffuse_png, paths["canvas_texture"])
        normal_res = ref(paths["normal_atlas"], paths["canvas_texture"])
        _fsio.write_text(paths["canvas_texture"], build_godot_canvas_texture(diffuse_res, normal_res))
        report["files"] += [paths["normal_atlas"], paths["canvas_texture"]]
        report["normal_atlas"] = paths["normal_atlas"]
        report["canvas_texture"] = {"tres": paths["canvas_texture"], "diffuse_res_path": diffuse_res, "normal_res_path": normal_res}

    if emit_emission:
        e_atlas = np.zeros((ah, aw, 4), dtype=np.uint8)
        opaque_total = 0
        hot_frames = []
        for fname, im, (x, y, w, h), _ in placed:
            emap = np.asarray(emission_mask_image(im, emissive=spec, min_chroma=min_chroma,
                                                  min_lightness=min_lightness, exclude=excl))
            e_atlas[y : y + h, x : x + w] = emap
            opaque = int((np.asarray(im)[..., 3] >= _ALPHA_OPAQUE).sum())
            opaque_total += opaque
            if int((emap[..., 3] > 0).sum()) / max(1, opaque) > COVERAGE_WARN:
                hot_frames.append(fname)
        report["emissive_pixels"] = int((e_atlas[..., 3] > 0).sum())
        report["emissive_coverage"] = round(report["emissive_pixels"] / max(1, opaque_total), 4)
        if report["emissive_coverage"] > COVERAGE_WARN:
            label = f"atlas {name!r}"
            if hot_frames:
                more = ", ..." if len(hot_frames) > 5 else ""
                label += f" ({len(hot_frames)}/{len(placed)} frames over: {', '.join(hot_frames[:5])}{more})"
            report["warnings"].append(_coverage_warning(label, report["emissive_coverage"]))
        _extrude_rects(e_atlas, [r for _, _, r, _ in placed], extrude)
        _fsio.save_image(paths["emission_atlas"], Image.fromarray(e_atlas, "RGBA"))
        shader_res = ref(paths["emission_shader"], paths["emission_material"])
        emission_res = ref(paths["emission_atlas"], paths["emission_material"])
        _fsio.write_text(paths["emission_shader"], build_godot_emission_shader())
        _fsio.write_text(paths["emission_material"], build_godot_emission_material(shader_res, emission_res))
        report["files"] += [paths["emission_atlas"], paths["emission_shader"], paths["emission_material"]]
        report["emission_atlas"] = paths["emission_atlas"]
        report["emission"] = {
            "shader": paths["emission_shader"],
            "material": paths["emission_material"],
            "shader_res_path": shader_res,
            "emission_res_path": emission_res,
        }
    return report
