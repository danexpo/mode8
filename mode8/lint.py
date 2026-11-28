"""mode8.lint: Deterministic sprite contract linter for agent-driven pixel-art workflows.

Checks binary alpha, exact dimensions, locked palette membership, stray pixel islands,
optional interior-black discipline, and (when a draft is supplied) silhouette IoU + mirrored-IoU facing.
"""
from __future__ import annotations

import numpy as np
from PIL import Image

from .pixelize import load_palette, load_palette_set, nearest_palette, srgb_to_oklab

MAX_PIXELS_LISTED = 2000
KEY_FRINGE_DIST = 0.14  # OKLab distance under which a boundary pixel counts as chroma-key fringe

def components(mask: list[list[bool]], w: int, h: int) -> list[list[tuple[int, int]]]:
    """Return 8-connected opaque pixel components as lists of (x, y)."""
    seen: set[tuple[int, int]] = set()
    comps: list[list[tuple[int, int]]] = []
    for y in range(h):
        for x in range(w):
            if mask[y][x] and (x, y) not in seen:
                stack = [(x, y)]
                comp: list[tuple[int, int]] = []
                seen.add((x, y))
                while stack:
                    cx, cy = stack.pop()
                    comp.append((cx, cy))
                    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
                        nx, ny = cx + dx, cy + dy
                        if 0 <= nx < w and 0 <= ny < h and mask[ny][nx] and (nx, ny) not in seen:
                            seen.add((nx, ny))
                            stack.append((nx, ny))
                comps.append(comp)
    return comps


def _opaque_mask(im: Image.Image) -> np.ndarray:
    return np.asarray(im.convert("RGBA"))[..., 3] >= 128


def clean_stray_islands(im: Image.Image, min_ratio: float = 0.04, min_px: int = 3) -> Image.Image:
    """Remove tiny disconnected speckles apart from the main sprite body and binarize alpha."""
    arr = np.array(im.convert("RGBA"))
    h, w = arr.shape[:2]
    mask = arr[..., 3] >= 128
    comps = sorted(components(mask.tolist(), w, h), key=len, reverse=True)
    if not comps:
        return Image.fromarray(arr, "RGBA")
    main_sz = len(comps[0])
    keep = np.zeros((h, w), dtype=bool)
    for i, comp in enumerate(comps):
        if i == 0 or (len(comp) >= min_px and len(comp) >= main_sz * min_ratio):
            xs, ys = zip(*comp)
            keep[list(ys), list(xs)] = True
    arr[keep, 3] = 255
    arr[~keep] = 0
    return Image.fromarray(arr, "RGBA")


def _neighbors4(mask: np.ndarray, outside: bool = False) -> np.ndarray:
    """True where at least one 4-connected neighbour of a pixel is set (`outside` pads the border)."""
    p = np.pad(mask, 1, constant_values=outside)
    return p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]


def _outline_only(im: Image.Image, color: tuple[int, int, int] = (0, 0, 0)) -> Image.Image:
    """Paint the 4-connected ring around opaque pixels: binary dilation XOR the alpha >= 128 mask."""
    arr = np.array(im.convert("RGBA"))
    opaque = arr[..., 3] >= 128
    arr[_neighbors4(opaque) & ~opaque] = (*color, 255)
    return Image.fromarray(arr, "RGBA")


def add_outer_outline(im: Image.Image, color: tuple[int, int, int] = (0, 0, 0)) -> Image.Image:
    """Add a crisp 1px 4-connected outer outline on transparent pixels adjacent to opaque pixels."""
    return _outline_only(clean_stray_islands(im), color)


def _sorted_pts(mask_or_pts) -> list[tuple[int, int]]:
    if isinstance(mask_or_pts, np.ndarray):
        ys, xs = np.nonzero(mask_or_pts)  # row-major => already sorted by (y, x)
        return list(zip(xs.tolist(), ys.tolist()))
    return sorted(mask_or_pts, key=lambda p: (p[1], p[0]))


def _fmt_pts(pts: list[tuple[int, int]], n: int = 10) -> str:
    pts = _sorted_pts(pts)
    s = " ".join(f"({x},{y})" for x, y in pts[:n])
    return s + (f" ... (+{len(pts) - n} more)" if len(pts) > n else "")


def _issue(rule: str, msg: str, pts: list[tuple[int, int]] | None = None) -> dict:
    out: dict = {"rule": rule, "msg": msg}
    if pts is not None:
        pts = _sorted_pts(pts)
        out["pixels"] = [[int(x), int(y)] for x, y in pts[:MAX_PIXELS_LISTED]]
        out["pixel_count"] = len(pts)
    return out


def _palette_set(palette) -> set[tuple[int, int, int]] | None:
    if palette is None:
        return None
    if isinstance(palette, str):
        return load_palette_set(palette)
    if isinstance(palette, np.ndarray):
        return {tuple(int(v) for v in row) for row in palette.reshape(-1, 3)}
    return {tuple(int(v) for v in c) for c in palette}


def key_fringe_mask(arr_or_im, key_color: tuple[int, int, int], max_dist: float = KEY_FRINGE_DIST) -> np.ndarray:
    """Boundary opaque non-black pixels (4-adjacent to transparency) within `max_dist` OKLab of `key_color`."""
    arr = np.asarray(arr_or_im.convert("RGBA")) if isinstance(arr_or_im, Image.Image) else np.asarray(arr_or_im)
    rgb, alpha = arr[..., :3], arr[..., 3]
    opaque = alpha >= 128
    boundary = opaque & _neighbors4(~opaque)
    boundary &= ~(rgb == 0).all(axis=-1)
    if not boundary.any():
        return boundary
    key_lab = srgb_to_oklab(np.array(key_color[:3], dtype=float))
    d = np.sqrt(((srgb_to_oklab(rgb[boundary]) - key_lab) ** 2).sum(axis=-1))
    out = np.zeros_like(boundary)
    out[boundary] = d <= max_dist
    return out


def lint_image(
    im: Image.Image,
    size: tuple[int, int] | None = None,
    palette=None,
    draft_image: Image.Image | str | None = None,
    min_iou: float = 0.60,
    max_colors: int | None = None,
    allow_outline_black: bool = True,
    check_interior_black: bool = False,
    file_label: str = "<memory>",
    key_color: tuple[int, int, int] | None = None,
    check_key_fringe: bool = False,
) -> dict:
    """Run hard pixel-art contract checks on an in-memory image and return a JSON-friendly report.

    With `key_color`, boundary opaque non-black pixels within OKLab distance :data:`KEY_FRINGE_DIST`
    of the chroma key are counted as `metrics["key_fringe_pixels"]` (a warning, or an error when
    `check_key_fringe=True`).
    """
    arr = np.asarray(im.convert("RGBA"))
    h, w = arr.shape[:2]
    rgb, alpha = arr[..., :3], arr[..., 3]
    errors: list[dict] = []
    warnings: list[dict] = []
    metrics: dict = {}

    pal = _palette_set(palette)
    if pal is not None and allow_outline_black:
        pal = pal | {(0, 0, 0)}

    if size and (w, h) != tuple(size):
        errors.append(_issue("size", f"image is {w}x{h}, expected {size[0]}x{size[1]}"))

    partial = (alpha > 0) & (alpha < 255)
    if partial.any():
        pts = _sorted_pts(partial)
        errors.append(_issue("alpha", f"{len(pts)} semi-transparent pixels: {_fmt_pts(pts)}", pts))

    opaque = alpha >= 128
    n_opaque = int(opaque.sum())
    metrics["opaque_pixels"] = n_opaque
    if n_opaque == 0:
        errors.append(_issue("empty", "no opaque pixels"))
        return {"file": file_label, "size": [w, h], "pass": False, "errors": errors, "warnings": warnings, "metrics": metrics}

    packed = (rgb[..., 0].astype(np.int64) << 16) | (rgb[..., 1].astype(np.int64) << 8) | rgb[..., 2]
    uniq, counts = np.unique(packed[opaque], return_counts=True)
    colors = {((int(c) >> 16) & 255, (int(c) >> 8) & 255, int(c) & 255): int(n) for c, n in zip(uniq, counts)}
    metrics["colors"] = len(colors)
    if max_colors is not None and len(colors) > max_colors:
        errors.append(_issue("max_colors", f"{len(colors)} colors exceeds cap of {max_colors}"))

    if pal is not None:
        off = [c for c in colors if c not in pal]
        if off:
            off_packed = np.array([(r << 16) | (g << 8) | b for r, g, b in off], dtype=np.int64)
            pts = _sorted_pts(opaque & np.isin(packed, off_packed))
            hexes = ", ".join("#%02x%02x%02x" % c for c in off[:8])
            errors.append(_issue("palette", f"{len(off)} off-palette colors ({hexes}), {len(pts)} px: {_fmt_pts(pts)}", pts))

    comps = sorted(components(opaque.tolist(), w, h), key=len, reverse=True)
    metrics["components"] = len(comps)
    small = [p for c in comps[1:] if len(c) <= 2 for p in c]
    if len(small) > 2:
        errors.append(_issue("stray", f"{len(small)} stray pixels in tiny islands: {_fmt_pts(small)}", small))
    elif small:
        warnings.append(_issue("stray", f"{len(small)} detached pixel(s): {_fmt_pts(small)}", small))

    if check_interior_black:
        black = opaque & (rgb == 0).all(axis=-1)
        # Allow 1px outer outline pixels touching transparency (including 1px concave notches via 8-connectivity)
        padded_bg = np.pad(~opaque, 1, mode="constant", constant_values=True)
        touches_bg8 = (
            padded_bg[:-2, :-2] | padded_bg[:-2, 1:-1] | padded_bg[:-2, 2:]
            | padded_bg[1:-1, :-2] | padded_bg[1:-1, 2:]
            | padded_bg[2:, :-2] | padded_bg[2:, 1:-1] | padded_bg[2:, 2:]
        )
        interior = black & ~touches_bg8
        metrics["interior_black_pixels"] = int(interior.sum())
        if interior.any():
            pts = _sorted_pts(interior)
            errors.append(_issue(
                "interior_black",
                f"{len(pts)} pure-black pixels inside the sprite body (#000000 is reserved for the 1px outer outline): {_fmt_pts(pts)}",
                pts,
            ))

    if key_color is not None:
        fringe = key_fringe_mask(arr, key_color)
        metrics["key_fringe_pixels"] = int(fringe.sum())
        if fringe.any():
            pts = _sorted_pts(fringe)
            hx = "#%02x%02x%02x" % tuple(int(v) for v in key_color[:3])
            issue = _issue("key_fringe", f"{len(pts)} edge pixels close to chroma key {hx}: {_fmt_pts(pts)}", pts)
            (errors if check_key_fringe else warnings).append(issue)

    if draft_image is not None:
        d = Image.open(draft_image) if isinstance(draft_image, str) else draft_image
        d = d.convert("RGBA")
        if d.size != (w, h):
            errors.append(_issue("draft", f"draft is {d.size[0]}x{d.size[1]}, sprite is {w}x{h}"))
        else:
            dm = _opaque_mask(d)

            def _iou(b: np.ndarray) -> float:
                union = int((opaque | b).sum())
                return int((opaque & b).sum()) / union if union else 0.0

            iou_direct, iou_mirror = _iou(dm), _iou(dm[:, ::-1])
            metrics["draft_iou"] = round(iou_direct, 3)
            metrics["draft_iou_mirrored"] = round(iou_mirror, 3)
            if iou_mirror > iou_direct + 0.08:
                errors.append(_issue(
                    "facing",
                    f"sprite matches MIRRORED draft better (IoU {iou_mirror:.2f} vs {iou_direct:.2f}): wrong facing direction",
                ))
            elif iou_direct < min_iou:
                errors.append(_issue(
                    "silhouette",
                    f"silhouette IoU {iou_direct:.2f} < {min_iou:.2f}: shape drifted from draft",
                ))

    return {
        "file": file_label,
        "size": [w, h],
        "pass": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "metrics": metrics,
    }


def lint_sprite(
    path: str,
    size: tuple[int, int] | None = None,
    palette=None,
    draft: str | None = None,
    min_iou: float = 0.60,
    max_colors: int | None = None,
    allow_outline_black: bool = True,
    check_interior_black: bool = False,
    key_color: tuple[int, int, int] | None = None,
    check_key_fringe: bool = False,
) -> dict:
    """Run hard pixel-art contract checks on a PNG file and return a structured JSON-friendly report."""
    with Image.open(path) as im:
        im.load()
        draft_im = None
        if draft:
            with Image.open(draft) as d:
                draft_im = d.convert("RGBA")
        return lint_image(
            im,
            size=size,
            palette=palette,
            draft_image=draft_im,
            min_iou=min_iou,
            max_colors=max_colors,
            allow_outline_black=allow_outline_black,
            check_interior_black=check_interior_black,
            file_label=path,
            key_color=key_color,
            check_key_fringe=check_key_fringe,
        )


def fix_sprite_image(
    im: Image.Image,
    palette=None,
    allow_outline_black: bool = True,
    remove_stray: bool = True,
    outline_black: bool = False,
    metric: str = "redmean",
    fix_interior_black: bool = False,
) -> tuple[Image.Image, dict]:
    """Auto-repair common contract violations and report what changed.

    Binarizes alpha (>=128 opaque), removes stray islands, snaps off-palette opaque pixels onto
    `palette` (pure black is kept when `allow_outline_black`), optionally replaces interior pure-black
    pixels when `fix_interior_black=True`, and optionally adds a 1px black outline.
    """
    arr = np.array(im.convert("RGBA"))
    report: dict = {
        "alpha_binarized": 0,
        "stray_removed": 0,
        "palette_snapped": 0,
        "interior_black_fixed": 0,
        "outline_added": 0,
    }

    a = arr[..., 3]
    partial = (a > 0) & (a < 255)
    report["alpha_binarized"] = int(partial.sum())
    opaque = a >= 128
    arr[..., 3] = np.where(opaque, 255, 0).astype(np.uint8)
    arr[~opaque] = 0
    out = Image.fromarray(arr, "RGBA")

    if remove_stray:
        before = int(opaque.sum())
        out = clean_stray_islands(out)
        report["stray_removed"] = before - int(_opaque_mask(out).sum())

    pal_arr = None
    if palette is not None:
        pal_arr = load_palette(palette) if isinstance(palette, str) else np.array(
            sorted(_palette_set(palette)), dtype=np.uint8
        ).reshape(-1, 3)
        allowed = _palette_set(pal_arr) | ({(0, 0, 0)} if allow_outline_black else set())
        arr = np.array(out)
        rgb = arr[..., :3]
        op = arr[..., 3] >= 128
        allowed_packed = np.array([(r << 16) | (g << 8) | b for r, g, b in allowed], dtype=np.int64)
        packed = (rgb[..., 0].astype(np.int64) << 16) | (rgb[..., 1].astype(np.int64) << 8) | rgb[..., 2]
        bad = op & ~np.isin(packed, allowed_packed)
        if bad.any():
            arr[bad, :3] = nearest_palette(rgb[bad], pal_arr, metric)
        report["palette_snapped"] = int(bad.sum())
        out = Image.fromarray(arr, "RGBA")

    if fix_interior_black:
        arr = np.array(out)
        rgb = arr[..., :3]
        op = arr[..., 3] >= 128
        black = op & (rgb == 0).all(axis=-1)
        padded_bg = np.pad(~op, 1, mode="constant", constant_values=True)
        touches_bg8 = (
            padded_bg[:-2, :-2] | padded_bg[:-2, 1:-1] | padded_bg[:-2, 2:]
            | padded_bg[1:-1, :-2] | padded_bg[1:-1, 2:]
            | padded_bg[2:, :-2] | padded_bg[2:, 1:-1] | padded_bg[2:, 2:]
        )
        interior = black & ~touches_bg8
        if interior.any():
            if pal_arr is not None:
                non_black = pal_arr[~(pal_arr == 0).all(axis=-1)]
            else:
                sprite_nb = rgb[op & ~black]
                non_black = np.unique(sprite_nb.reshape(-1, 3), axis=0) if len(sprite_nb) else np.array([[24, 24, 48]], dtype=np.uint8)
            if len(non_black) == 0:
                non_black = np.array([[24, 24, 48]], dtype=np.uint8)
            arr[interior, :3] = nearest_palette(rgb[interior], non_black, metric)
            report["interior_black_fixed"] = int(interior.sum())
            out = Image.fromarray(arr, "RGBA")

    if outline_black:
        before = int(_opaque_mask(out).sum())
        out = _outline_only(out)
        report["outline_added"] = int(_opaque_mask(out).sum()) - before

    return out, report
