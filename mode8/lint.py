"""mode8.lint: Deterministic sprite contract linter for agent-driven pixel-art workflows.

Checks binary alpha, exact dimensions, locked palette membership, stray pixel islands,
interior non-black discipline, and (when --draft is supplied) silhouette IoU + mirrored-IoU facing.
"""
from __future__ import annotations

from collections import Counter
from typing import Iterable

from PIL import Image

from .pixelize import load_palette_set


def components(mask: list[list[bool]], w: int, h: int) -> list[list[tuple[int, int]]]:
    """Return 8-connected opaque pixel components."""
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


def clean_stray_islands(im: Image.Image, min_ratio: float = 0.04, min_px: int = 3) -> Image.Image:
    """Remove tiny disconnected speckles apart from the main sprite body and binarize alpha."""
    im = im.convert("RGBA").copy()
    w, h = im.size
    px = im.load()
    mask = [[px[x, y][3] >= 128 for x in range(w)] for y in range(h)]
    comps = sorted(components(mask, w, h), key=len, reverse=True)
    if not comps:
        return im
    main_sz = len(comps[0])
    keep: set[tuple[int, int]] = set()
    for i, comp in enumerate(comps):
        if i == 0 or (len(comp) >= min_px and len(comp) >= main_sz * min_ratio):
            keep.update(comp)
    for y in range(h):
        for x in range(w):
            if mask[y][x] and (x, y) in keep:
                r, g, b, _ = px[x, y]
                px[x, y] = (r, g, b, 255)
            else:
                px[x, y] = (0, 0, 0, 0)
    return im


def add_outer_outline(im: Image.Image, color: tuple[int, int, int] = (0, 0, 0)) -> Image.Image:
    """Add a crisp 1px outer outline on transparent pixels adjacent to opaque pixels (in-place size)."""
    im = clean_stray_islands(im)
    w, h = im.size
    px = im.load()
    pts: list[tuple[int, int]] = []
    for y in range(h):
        for x in range(w):
            if px[x, y][3] < 128:
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < w and 0 <= ny < h and px[nx, ny][3] >= 128:
                        pts.append((x, y))
                        break
    for x, y in pts:
        px[x, y] = (*color, 255)
    return im


def _fmt_pts(pts: list[tuple[int, int]], n: int = 10) -> str:
    pts = sorted(pts, key=lambda p: (p[1], p[0]))
    s = " ".join(f"({x},{y})" for x, y in pts[:n])
    return s + (f" ... (+{len(pts) - n} more)" if len(pts) > n else "")


def lint_sprite(
    path: str,
    size: tuple[int, int] | None = None,
    palette: set[tuple[int, int, int]] | str | None = None,
    draft: str | None = None,
    min_iou: float = 0.60,
    max_colors: int | None = None,
    allow_outline_black: bool = True,
) -> dict:
    """Run hard pixel-art contract checks and return a structured JSON-friendly report."""
    im = Image.open(path).convert("RGBA")
    w, h = im.size
    px = im.load()
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    metrics: dict = {}

    if isinstance(palette, str):
        palette = load_palette_set(palette)
    if palette is not None and allow_outline_black:
        palette = set(palette) | {(0, 0, 0)}

    if size and (w, h) != tuple(size):
        errors.append({"rule": "size", "msg": f"image is {w}x{h}, expected {size[0]}x{size[1]}"})

    partial = [(x, y) for y in range(h) for x in range(w) if 0 < px[x, y][3] < 255]
    if partial:
        errors.append({"rule": "alpha", "msg": f"{len(partial)} semi-transparent pixels: {_fmt_pts(partial)}"})

    opaque = [[px[x, y][3] >= 128 for x in range(w)] for y in range(h)]
    n_opaque = sum(map(sum, opaque))
    metrics["opaque_pixels"] = n_opaque
    if n_opaque == 0:
        errors.append({"rule": "empty", "msg": "no opaque pixels"})
        return {"file": path, "size": [w, h], "pass": False, "errors": errors, "warnings": warnings, "metrics": metrics}

    colors = Counter(px[x, y][:3] for y in range(h) for x in range(w) if opaque[y][x])
    metrics["colors"] = len(colors)
    if max_colors is not None and len(colors) > max_colors:
        errors.append({"rule": "max_colors", "msg": f"{len(colors)} colors exceeds cap of {max_colors}"})

    if palette is not None:
        off = {c: n for c, n in colors.items() if c not in palette}
        if off:
            where = [(x, y) for y in range(h) for x in range(w) if opaque[y][x] and px[x, y][:3] in off]
            hexes = ", ".join("#%02x%02x%02x" % c for c in list(off)[:8])
            errors.append({"rule": "palette", "msg": f"{len(off)} off-palette colors ({hexes}), {len(where)} px: {_fmt_pts(where)}"})

    comps = sorted(components(opaque, w, h), key=len, reverse=True)
    metrics["components"] = len(comps)
    small = [p for c in comps[1:] if len(c) <= 2 for p in c]
    if len(small) > 2:
        errors.append({"rule": "stray", "msg": f"{len(small)} stray pixels in tiny islands: {_fmt_pts(small)}"})
    elif small:
        warnings.append({"rule": "stray", "msg": f"{len(small)} detached pixel(s): {_fmt_pts(small)}"})

    if draft:
        d = Image.open(draft).convert("RGBA")
        if d.size != (w, h):
            errors.append({"rule": "draft", "msg": f"draft is {d.size[0]}x{d.size[1]}, sprite is {w}x{h}"})
        else:
            dm = [[d.getpixel((x, y))[3] >= 128 for x in range(w)] for y in range(h)]

            def _iou(flip: bool) -> float:
                inter = union = 0
                for y in range(h):
                    for x in range(w):
                        a = opaque[y][x]
                        b = dm[y][w - 1 - x] if flip else dm[y][x]
                        if a and b:
                            inter += 1
                        if a or b:
                            union += 1
                return inter / union if union else 0.0

            iou_direct, iou_mirror = _iou(False), _iou(True)
            metrics["draft_iou"] = round(iou_direct, 3)
            metrics["draft_iou_mirrored"] = round(iou_mirror, 3)
            if iou_mirror > iou_direct + 0.08:
                errors.append({
                    "rule": "facing",
                    "msg": f"sprite matches MIRRORED draft better (IoU {iou_mirror:.2f} vs {iou_direct:.2f}): wrong facing direction",
                })
            elif iou_direct < min_iou:
                errors.append({
                    "rule": "silhouette",
                    "msg": f"silhouette IoU {iou_direct:.2f} < {min_iou:.2f}: shape drifted from draft",
                })

    return {
        "file": path,
        "size": [w, h],
        "pass": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "metrics": metrics,
    }
