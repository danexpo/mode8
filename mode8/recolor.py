"""mode8.recolor: Deterministic palette-swap variants + a Godot 4 palette-swap shader.

  * :func:`ramp_groups` splits a palette into coherent hue / neutral ramps (dark -> light, OKLab L).
  * :func:`auto_color_map` maps every source color onto a destination palette, ramp to ramp, keeping
    each color's relative lightness position (ramps of different lengths are resampled).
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


def auto_color_map(src_palette, dst_palette, *, lightness_order: bool = False) -> dict[RGB, RGB]:
    """Deterministically map each non-black `src_palette` color onto a non-black `dst_palette` color.

    Neutral ramps map onto the destination neutral ramp (or, without one, onto the whole destination
    palette by lightness); chromatic ramps
    are paired by size rank (largest with largest, cycling when the destination has fewer). Within a
    ramp each color keeps its relative dark -> light position, resampled onto the target ramp length;
    single-color ramps use their lightness position within the whole source palette. `#000000` is
    never a source or target (the outer outline is preserved separately).

    With `lightness_order` (used when the source colors are inferred from the sprites themselves) the
    sprite's value structure wins over ramp pairing: every color takes the destination color at its
    lightness position across the whole destination palette, picking among the destination colors
    near that lightness the one closest in hue (a neutral source prefers a neutral target), and the
    mapping never lets a lighter source color land darker than a darker one. A sprite drawn with
    several material ramps (steel, cloth, skin) then keeps its shading order; only an explicit
    source palette pairs ramp with ramp.
    """
    src_r = ramp_groups(src_palette)
    dst_r = ramp_groups(dst_palette)
    if not dst_r:
        raise InputError("destination palette has no non-black colors", param="target_palette")
    if not src_r:
        return {}
    d_neutral = [r for r in dst_r if _ramp_is_neutral(r)]
    d_chrom = sorted((r for r in dst_r if not _ramp_is_neutral(r)), key=lambda r: (-len(r), _ramp_hue(r)))
    s_chrom = sorted((r for r in src_r if not _ramp_is_neutral(r)), key=lambda r: (-len(r), _ramp_hue(r)))
    s_neutral = [r for r in src_r if _ramp_is_neutral(r)]
    dst_all = sorted((c for r in dst_r for c in r), key=lambda c: (float(_lch([c])[0][0]), c))

    all_src = [c for r in src_r for c in r]
    L_all, _, _ = _lch(all_src)
    lo, hi = float(L_all.min()), float(L_all.max())
    lum = {c: float(L_all[i]) for i, c in enumerate(all_src)}

    def assign(ramp: list[RGB], target: list[RGB], out: dict, by_global: bool = False) -> None:
        n, m = len(ramp), len(target)
        for k, c in enumerate(ramp):
            if n > 1 and not by_global:
                pos = k / (n - 1)
            else:
                pos = (lum[c] - lo) / (hi - lo) if hi - lo > 1e-9 else 0.5
            out[c] = target[min(m - 1, max(0, int(round(pos * (m - 1)))))]

    mapping: dict[RGB, RGB] = {}
    if lightness_order:
        _assign_by_value_and_hue(all_src, dst_all, lum, lo, hi, mapping)
        return mapping
    for ramp in s_neutral:
        if d_neutral:
            assign(ramp, d_neutral[0], mapping)
        else:  # no grey ramp to land on: keep each neutral's lightness across the whole destination
            assign(ramp, dst_all, mapping, by_global=True)
    for i, ramp in enumerate(s_chrom):
        assign(ramp, d_chrom[i % len(d_chrom)] if d_chrom else d_neutral[0], mapping)
    return mapping


#: How far (OKLab L) from the wanted lightness a destination color may be to win on hue instead.
VALUE_WINDOW = 0.08


def _assign_by_value_and_hue(src: list[RGB], dst_all: list[RGB], lum: dict, lo: float, hi: float,
                             out: dict) -> None:
    """Map every `src` color by global lightness position, hue as the tie-break (see auto_color_map)."""
    dst = sorted(set(dst_all), key=lambda c: (float(_lch([c])[0][0]), c))
    dL, dC, dH = _lch(dst)
    d_lo, d_hi = float(dL.min()), float(dL.max())
    sL, sC, sH = _lch(list(src))
    s_info = {c: (float(sC[i]), float(sH[i])) for i, c in enumerate(src)}
    floor = -1.0
    for c in sorted(src, key=lambda c: (lum[c], c)):
        pos = (lum[c] - lo) / (hi - lo) if hi - lo > 1e-9 else 0.5
        want = d_lo + pos * (d_hi - d_lo)
        pool = [i for i in range(len(dst)) if dL[i] >= floor - 1e-9] or list(range(len(dst)))
        near = [i for i in pool if abs(dL[i] - want) <= VALUE_WINDOW] or \
            [min(pool, key=lambda i: (abs(dL[i] - want), i))]
        chroma, hue = s_info[c]
        if chroma < NEUTRAL_CHROMA:
            best = min(near, key=lambda i: (float(dC[i]), abs(dL[i] - want), i))
        else:
            best = min(near, key=lambda i: (float(dC[i]) < NEUTRAL_CHROMA, _hue_dist(hue, float(dH[i])),
                                            abs(dL[i] - want), i))
        out[c] = dst[best]
        floor = float(dL[best])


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
        mapping = auto_color_map(src, dst_cols, lightness_order=not from_palette)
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
    Pass `lightness_order=True` when `src_palette` was inferred from the sprites (see
    :func:`auto_color_map`) so the shader rows match :func:`recolor_sprites` without a source palette.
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
