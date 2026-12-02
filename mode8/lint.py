"""mode8.lint: Deterministic pixel-art linter for agent-driven workflows.

Contract checks: binary alpha, exact dimensions, locked palette membership, stray pixel islands, optional
interior-black discipline and, with a draft, facing (mirrored silhouette) plus the advisory ``pose_match``.
With an ``art_type`` the measured rules of the quality bar gate too (:data:`GATE_RULES`, thresholds calibrated
on tests/quality/fixtures): uneven pixels, fidelity to the render, palette fit, noise, dither, color budget,
background residue, frames, double outlines, subject fill, baked shadows and, for tiles, seams and lattices.
"""
from __future__ import annotations

import numpy as np
from PIL import Image

from .errors import InputError
from .pixelize import load_palette, load_palette_set, nearest_palette, palette_colors, srgb_to_oklab

MAX_PIXELS_LISTED = 2000
KEY_FRINGE_DIST = 0.14  # OKLab distance under which a boundary pixel counts as chroma-key fringe

# Measured gate rules of the quality bar (plan section 1.1), applied when lint_image gets an `art_type`.
# Thresholds were calibrated on the round 1 review set: today's shipped outputs that fail by eye fail here
# with a named rule, and the grid-aware pipeline's outputs of the same renders pass (tests/test_gen_quality.py).
GATE_RULES = ("grid", "fidelity", "palette_fit", "orphan_ratio", "dither", "color_budget", "key_residue",
              "frame_border", "double_outline", "subject_fill", "ground_shadow", "tile_seam", "tile_lattice",
              "detail_loss", "sharpness", "value_structure", "bg_shape")
GATE_PROFILES: dict[str, dict] = {
    #             transparent  orphans  colors  anchor
    "sprite":    {"transparent": True, "orphan_ratio": 0.10, "max_colors": 16, "anchor": "bottom"},
    "topdown":   {"transparent": True, "orphan_ratio": 0.10, "max_colors": 16, "anchor": "bottom"},
    "icon":      {"transparent": True, "orphan_ratio": 0.10, "max_colors": 16, "anchor": "center"},
    "isometric": {"transparent": True, "orphan_ratio": 0.08, "max_colors": 24, "anchor": "center"},
    "portrait":  {"transparent": False, "orphan_ratio": 0.05, "max_colors": 32, "anchor": None},
    "scene":     {"transparent": False, "orphan_ratio": 0.06, "max_colors": 48, "anchor": None},
    "pc98":      {"transparent": False, "orphan_ratio": 0.16, "max_colors": 16, "anchor": None, "dither_ok": True, "sharpness": 0.60},
    "vn_bust":   {"transparent": True, "orphan_ratio": 0.08, "max_colors": 24, "anchor": "bottom", "sharpness": 0.65},
    "tile":      {"transparent": False, "orphan_ratio": 0.04, "max_colors": 16, "anchor": None},
}
GATE_FLAT_ORPHAN_RATIO = 0.005  # P2: specks inside a flat region
GATE_FIDELITY = 0.55  # P11: SSIM between the area-downscaled render and the output
GATE_PALETTE_FIT = 0.06  # P11: mean OKLab error the palette adds
GATE_DUPLICATE_LINES = 0.2  # P1: repeated detailed lines = upscaled / uneven pixels
GATE_CHECKER = 0.035  # P3: ordered-dither checkerboard share
GATE_COLOR_DIST = 0.02  # P7: closest allowed color pair (OKLab)
GATE_KEY_RESIDUE = 0.003  # P9: share of opaque pixels that are the background color
GATE_KEY_HUE_PIXELS = 2  # T1-2: key-hued blends (fringe) allowed anywhere in a transparent sprite
GATE_DOUBLE_OUTLINE = (0.85, 0.45)  # P8: boundary in one color, and that share of it doubled inward
GATE_MARGIN = 2  # P10: px per side on the tighter axis
GATE_TILE_SEAM = 1.8  # 1.2 T1: wrap difference / interior neighbour difference
GATE_TILE_PERIOD = 0.6  # 1.2 T2: autocorrelation peak away from the origin (a sheet of small tiles is ~0.9)
GATE_DETAIL_LOSS = 2.5  # T1-3: art reduced more than this without the grid-locked second pass loses its detail
GATE_SHARPNESS = 0.85  # T1-3: share of the render's edge contrast the output must keep
GATE_SHARPNESS_REFINED = 0.75  # ... after the grid-locked second pass (compared with the first render)
GATE_SHARPNESS_DITHER = 0.60  # ... when ordered dithering on a tight palette (e.g. 16-color pc98) is intentional
VALUE_ART_TYPES = ("sprite", "topdown", "icon", "isometric", "portrait")  # P5 is graded on subjects, not fields or cel-shaded VN busts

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


def _interior_black_mask(rgb: np.ndarray, opaque: np.ndarray) -> np.ndarray:
    """Opaque pure-black pixels with no transparent 8-neighbour (lint's ``interior_black`` rule).

    1px outer-outline pixels touching transparency (including 1px concave notches, via
    8-connectivity) are allowed; everything else that is #000000 counts as interior.
    """
    black = opaque & (rgb == 0).all(axis=-1)
    padded_bg = np.pad(~opaque, 1, mode="constant", constant_values=True)
    touches_bg8 = (
        padded_bg[:-2, :-2] | padded_bg[:-2, 1:-1] | padded_bg[:-2, 2:]
        | padded_bg[1:-1, :-2] | padded_bg[1:-1, 2:]
        | padded_bg[2:, :-2] | padded_bg[2:, 1:-1] | padded_bg[2:, 2:]
    )
    return black & ~touches_bg8


def close_interior_black(im: Image.Image, fallback: tuple[int, int, int] = (24, 24, 48)) -> tuple[Image.Image, int]:
    """Repaint interior pure-black pixels with their neighbouring body color; return `(image, count)`.

    An outline drawn into a narrow notch of a silhouette (the gap between two legs, a 1px dent)
    leaves black pixels whose every 8-neighbour is opaque, which ``lint --check-interior-black``
    rejects. Each such pixel takes the most common non-black opaque 4-neighbour color (ties: lowest
    RGB), repeated inward until the notch is closed; pixels with no colored neighbour at all get
    `fallback`. Alpha and every other pixel are untouched, so the result stays on-palette.
    """
    arr = np.array(im.convert("RGBA"))
    rgb = arr[..., :3]
    opaque = arr[..., 3] >= 128
    todo = _interior_black_mask(rgb, opaque)
    count = int(todo.sum())
    h, w = todo.shape
    while todo.any():
        filled: list[tuple[int, int, tuple[int, int, int]]] = []
        for y, x in zip(*np.nonzero(todo)):
            votes: dict[tuple[int, int, int], int] = {}
            for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                ny, nx = y + dy, x + dx
                if 0 <= ny < h and 0 <= nx < w and opaque[ny, nx] and not todo[ny, nx]:
                    c = tuple(int(v) for v in rgb[ny, nx])
                    if c != (0, 0, 0):
                        votes[c] = votes.get(c, 0) + 1
            if votes:
                filled.append((int(y), int(x), min(votes, key=lambda c: (-votes[c], c))))
        if not filled:
            arr[todo, :3] = fallback
            break
        for y, x, c in filled:
            arr[y, x, :3] = c
            todo[y, x] = False
    return Image.fromarray(arr, "RGBA"), count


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
    arr = palette_colors(palette)
    if arr is None:
        return None
    return {tuple(int(v) for v in row) for row in arr}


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
    draft: Image.Image | str | None = None,
    min_iou: float | None = None,
    max_colors: int | None = None,
    allow_outline_black: bool = True,
    check_interior_black: bool = False,
    file_label: str = "<memory>",
    key_color: tuple[int, int, int] | None = None,
    check_key_fringe: bool = False,
    *,
    art_type: str | None = None,
    reference: Image.Image | None = None,
    palette_fit: float | None = None,
    dither_ok: bool = False,
    min_pose_match: float | None = None,
    transparent: bool | None = None,
    key_measured: str | tuple[int, int, int] | None = None,
    tileable: bool = False,
    reduction: float | None = None,
    refined: bool = False,
    grid_reliable: bool | None = None,
) -> dict:
    """Run pixel-art checks on an in-memory image and return a JSON-friendly report.

    Contract rules always run: size, binary alpha, palette membership, color cap, stray islands, optional
    interior black and chroma-key fringe. `palette` is a bundled palette name, a palette file path or a color
    list; `draft` a 1x pose draft (image or PNG path).

    The draft silhouette match is reported as ``metrics["pose_match"]`` (IoU) and is advisory (BC6): it only
    gates with `min_pose_match` (``min_iou`` is the older name of the same threshold). A sprite that matches
    the mirrored draft clearly better still fails ``facing``.

    With `art_type` (a :data:`GATE_PROFILES` key) the measured rules of the quality bar gate too
    (:data:`GATE_RULES`): ``grid`` (no repeated detailed lines), ``fidelity`` (with `reference`, the render
    area-downscaled to the output), ``palette_fit`` (when given), ``orphan_ratio`` (and specks in flat
    regions), ``dither`` (unless `dither_ok`), ``color_budget``, ``key_residue`` (with `key_color` /
    `key_measured`), ``frame_border``, ``double_outline``, ``subject_fill`` (advisory with a draft) and
    ``ground_shadow``; with `tileable` also ``tile_seam`` and ``tile_lattice`` (section 1.2). `transparent`
    defaults to the art type's. Round 2 (T1-2/T1-3): ``detail_loss`` (`reduction`, the render's art pixels per
    output pixel, above :data:`GATE_DETAIL_LOSS` when the output was not `refined` by the grid-locked second
    pass), ``sharpness`` (with `reference`), ``value_structure`` and ``bg_shape``; ``key_residue`` also counts
    key-hued blends anywhere in the sprite.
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
        interior = _interior_black_mask(rgb, opaque)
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

    gate_pose = min_pose_match if min_pose_match is not None else min_iou
    if draft is not None:
        d = Image.open(draft) if isinstance(draft, str) else draft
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
            metrics["pose_match"] = round(iou_direct, 3)
            if iou_mirror > iou_direct + 0.08:
                errors.append(_issue(
                    "facing",
                    f"sprite matches MIRRORED draft better (IoU {iou_mirror:.2f} vs {iou_direct:.2f}): wrong facing direction",
                ))
            elif gate_pose is not None and iou_direct < gate_pose:
                errors.append(_issue(
                    "pose_match",
                    f"pose match {iou_direct:.2f} < {gate_pose:.2f}: the silhouette drifted from the draft",
                ))

    if art_type is not None:
        _gate_rules(arr, im, errors, warnings, metrics, art_type=art_type, reference=reference,
                    palette_fit=palette_fit, dither_ok=dither_ok, transparent=transparent,
                    key=key_measured if key_measured is not None else key_color, has_draft=draft is not None,
                    tileable=tileable, reduction=reduction, refined=refined, grid_reliable=grid_reliable)

    return {
        "file": file_label,
        "size": [w, h],
        "pass": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "metrics": metrics,
    }


def _hex_rgb(key) -> tuple[int, int, int]:
    if isinstance(key, str):
        h = key.lstrip("#")
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return tuple(int(v) for v in key[:3])  # type: ignore[return-value]


def _gate_rules(arr, im, errors, warnings, metrics, *, art_type, reference, palette_fit, dither_ok, transparent,
                key, has_draft, tileable=False, reduction=None, refined=False, grid_reliable=None) -> None:
    """Apply the measured quality-bar rules (plan section 1.1) for `art_type`; see :data:`GATE_RULES`."""
    from . import quality as Q

    if art_type not in GATE_PROFILES:
        raise InputError(f"unknown art_type {art_type!r} for lint; expected one of {tuple(GATE_PROFILES)}",
                         param="art_type")
    prof = GATE_PROFILES[art_type]
    tr = prof["transparent"] if transparent is None else bool(transparent)
    dither_allowed = bool(dither_ok) or bool(prof.get("dither_ok"))
    metrics["art_type"] = art_type

    dup = Q.duplicate_line_ratio(im)
    metrics["duplicate_lines"] = dup["ratio"]
    if dup["ratio"] > GATE_DUPLICATE_LINES:
        errors.append(_issue("grid", f"{dup['ratio']:.0%} of detailed rows/columns repeat their neighbour: the art "
                                     "was upscaled or has uneven pixel sizes (P1)"))

    # an opaque picture merged by a fractional factor (a subject fitted into its box is scaled by design)
    if reduction is not None and grid_reliable and not tr and 1.1 < float(reduction) <= GATE_DETAIL_LOSS:
        r_ = float(reduction)
        if abs(r_ - round(r_)) > 0.1:
            metrics["uneven_reduction"] = round(r_, 3)
            errors.append(_issue("grid", f"the render's pixel grid was merged {r_:.1f}:1, not a whole number of art "
                                         "pixels per output pixel: uneven pixels, dashes and speckle (P1)"))
    if reference is not None:
        fid = Q.fidelity(im, reference)
        metrics["fidelity"] = fid
        if fid < GATE_FIDELITY:
            errors.append(_issue("fidelity", f"fidelity {fid:.2f} < {GATE_FIDELITY}: the output no longer looks like "
                                             "the render it came from (P11)"))
        sh = Q.sharpness(im, reference)
        metrics["sharpness"] = sh
        # a second-pass sprite is redrawn on the target grid: its edges need not sit where the first render's
        # reduction put them, so it is held to a looser bar (round 2 calibration: crisp redraws scored 0.80-0.94);
        # ordered-dithered or 16-color cel-shaded art types (pc98, vn_bust) may set a profile sharpness limit.
        if "sharpness" in prof:
            limit = float(prof["sharpness"])
        elif dither_allowed:
            limit = GATE_SHARPNESS_DITHER
        else:
            limit = GATE_SHARPNESS_REFINED if refined else GATE_SHARPNESS
        if sh is not None and sh < limit:
            errors.append(_issue("sharpness", f"sharpness {sh:.2f} < {limit}: edges of the render were "
                                              "averaged away (soft or smeared)"))
    if reduction is not None:
        metrics["reduction"] = round(float(reduction), 3)
        metrics["refined"] = bool(refined)
        if float(reduction) > GATE_DETAIL_LOSS and not refined:
            errors.append(_issue("detail_loss", f"the render was reduced {float(reduction):.1f}:1 to fit (limit "
                                                f"{GATE_DETAIL_LOSS}:1 without the second pass): its detail is "
                                                "squeezed into mush; use two passes or a larger size"))
    if palette_fit is not None:
        metrics["palette_fit"] = round(float(palette_fit), 4)
        if palette_fit > GATE_PALETTE_FIT:
            errors.append(_issue("palette_fit", f"palette fit {palette_fit:.3f} > {GATE_PALETTE_FIT}: the palette "
                                                "cannot hold this art's colors (P11)"))

    vs = Q.value_structure(im, reference) if art_type in VALUE_ART_TYPES else {
        "groups": [], "dark_share": None, "ref_dark_share": None}
    metrics["value_groups"] = vs["groups"]
    metrics["dark_share"] = vs["dark_share"]
    metrics["ref_dark_share"] = vs["ref_dark_share"]
    probs = []
    warn_probs = []
    has_shaded_main = any(g["steps"] >= 3 and g["share"] >= 0.40 for g in vs["groups"] if not g.get("ink"))
    flat_err = []
    flat_warn = []
    for g in vs["groups"]:
        if g["steps"] < 3 and not g.get("ink"):
            # A 1-step group is always an unshaded flat cut-out. A 2-step secondary group (<35% share) alongside
            # a well-shaded dominant group (>=40% with 3+ steps) is normal cel-shaded trim on small palettes -> warn.
            if g["steps"] == 2 and has_shaded_main and g["share"] < 0.35:
                flat_warn.append(g)
            else:
                flat_err.append(g)
    if flat_err:
        g = max(flat_err, key=lambda g_: g_["share"])
        probs.append(f"a color group covering {g['share']:.0%} of the subject has only {g['steps']} value step(s)")
    elif flat_warn:
        g = max(flat_warn, key=lambda g_: g_["share"])
        warn_probs.append(f"a secondary color group covering {g['share']:.0%} of the subject has {g['steps']} value steps")
    if vs["dark_share"] is not None and vs["dark_share"] > Q.VALUE_DARK_SHARE:
        if vs["ref_dark_share"] is not None:
            if vs["ref_dark_share"] < 0.8 * vs["dark_share"]:
                probs.append(f"{vs['dark_share']:.0%} of the subject is near-black (the render: {vs['ref_dark_share']:.0%})")
        elif vs["dark_share"] > Q.VALUE_DARK_SHARE_STANDALONE:
            probs.append(f"{vs['dark_share']:.0%} of the subject is near-black")
        else:
            # Standalone lint has no reference render to tell dark clothing from crushed shading; warn instead of
            # contradicting a passing `mode8 gen` check.
            warn_probs.append(f"{vs['dark_share']:.0%} of the subject is near-black (no render reference to compare)")
    if probs:
        errors.append(_issue("value_structure", "value structure: " + "; ".join(probs) + ": flat or crushed "
                                                "shading (P5)"))
    if warn_probs:
        warnings.append(_issue("value_structure", "value structure: " + "; ".join(warn_probs)))

    orph = Q.orphan_stats(im)
    metrics["orphan_ratio"] = orph["ratio"]
    metrics["orphan_limit"] = prof["orphan_ratio"]
    metrics["flat_orphan_ratio"] = orph["flat_ratio"]
    if orph["ratio"] > prof["orphan_ratio"]:
        errors.append(_issue("orphan_ratio", f"{orph['ratio']:.1%} isolated single pixels (limit "
                                             f"{prof['orphan_ratio']:.0%} for {art_type}): the art is noisy (P2)",
                             orph["pixels"]))
    elif not dither_allowed and orph["flat_ratio"] > GATE_FLAT_ORPHAN_RATIO:
        errors.append(_issue("orphan_ratio", f"{orph['flat']} specks inside flat regions ({orph['flat_ratio']:.1%}): "
                                             "noise on a flat fill (P2)"))

    chk = Q.checker_ratio(im)
    metrics["checker_ratio"] = chk
    if chk > GATE_CHECKER and not dither_allowed:
        errors.append(_issue("dither", f"{chk:.1%} of 2x2 blocks are a checkerboard: ordered dither or speckle "
                                       "where none was asked for (P3)"))

    cs = Q.color_stats(im)
    budget = prof["max_colors"] + (1 if tr else 0)  # + the outline color
    metrics["color_budget"] = budget
    metrics["closest_colors"] = cs["min_dist"]
    metrics["rare_colors"] = cs["rare"]
    probs = []
    if cs["colors"] > budget:
        probs.append(f"{cs['colors']} colors > {budget}")
    if cs["min_dist"] is not None and cs["min_dist"] < GATE_COLOR_DIST:
        probs.append(f"two colors only {cs['min_dist']:.3f} apart")
    if cs["rare"] and int(metrics.get("opaque_pixels", 0)) >= 256:
        probs.append(f"{cs['rare']} color(s) used by fewer than 4 px")
    if probs:
        errors.append(_issue("color_budget", "color budget: " + "; ".join(probs) + " (P7)"))

    if key is not None and tr:
        km = Q.key_residue_mask(im, _hex_rgb(key))
        hue = Q.key_hue_mask(im, _hex_rgb(key))
        n_op = max(1, int(metrics.get("opaque_pixels", 0)))
        metrics["key_residue_pixels"] = int(km.sum())
        metrics["key_hue_pixels"] = int(hue.sum())
        both = km | hue
        if (km.sum() >= 3 and km.sum() / n_op > GATE_KEY_RESIDUE) or hue.sum() >= GATE_KEY_HUE_PIXELS:
            errors.append(_issue("key_residue", f"{int(both.sum())} px of background color left in the sprite "
                                                f"({int(hue.sum())} blended into its edges) (P9)", _sorted_pts(both)))

    sides = Q.frame_sides(im, tr)
    metrics["frame_sides"] = sides
    if sides:
        what = "the background was kept" if tr else "a border or frame is drawn"
        errors.append(_issue("frame_border", f"{what} on {', '.join(sides)} (P9)"))

    if tr:
        ds = Q.outline_double_share(im)
        metrics["outline_share"] = ds["outline"]
        metrics["double_outline"] = ds["double"]
        if ds["uniform"] >= GATE_DOUBLE_OUTLINE[0] and ds["double"] >= GATE_DOUBLE_OUTLINE[1]:
            errors.append(_issue("double_outline", f"{ds['double']:.0%} of the outline is doubled: an outline was "
                                                   "added outside the art's own dark line (P8)"))
        mg = Q.subject_margins(im)
        if mg is not None:
            metrics["subject_fill"] = mg["fill"]
            tight = min(mg["left"] + mg["right"], mg["top"] + mg["bottom"])
            bad = tight > 2 * GATE_MARGIN or (prof["anchor"] == "bottom" and mg["bottom"] > GATE_MARGIN)
            if bad:
                issue = _issue("subject_fill", f"the subject leaves {tight} px on its tighter axis"
                                               f"{' and floats ' + str(mg['bottom']) + ' px above the bottom' if prof['anchor'] == 'bottom' and mg['bottom'] > GATE_MARGIN else ''}"
                                               " (P10)")
                (warnings if has_draft else errors).append(issue)
        metrics["head_flat"] = Q.flat_patch(im, top=0.4)
        bs = Q.bg_shape(im)
        metrics["bg_shape"] = bs["found"]
        if bs["found"]:
            errors.append(_issue("bg_shape", f"a flat {bs['color']} shape lines {bs['edge_share']:.0%} of the edge and "
                                             f"covers {bs['area_share']:.0%} of the sprite: a backdrop was kept behind "
                                             "the subject (P9)"))
        gs = Q.ground_shadow_band(im)
        metrics["ground_shadow"] = bool(gs.get("found"))
        if gs.get("found"):
            errors.append(_issue("ground_shadow", "a dark bar runs under the feet, wider than the subject above it: "
                                                  "a baked ground shadow (P9)"))
    if tileable:
        tw_ = Q.tile_wrap_stats(im)
        metrics["tile_seam"] = tw_["seam"]
        metrics["tile_periodicity"] = tw_["periodicity"]
        metrics["tile_lattice"] = tw_["lattice"]
        if tw_["seam"] > GATE_TILE_SEAM:
            errors.append(_issue("tile_seam", f"the wrap seam is {tw_['seam']:.1f}x as strong as the texture's own "
                                              "edges: a visible seam when tiled (1.2 T1)"))
        if tw_["periodicity"] > GATE_TILE_PERIOD:
            errors.append(_issue("tile_lattice", f"the tile repeats inside itself (autocorrelation {tw_['periodicity']:.2f})"
                                                 ": a sheet of small tiles that reads as a grid (1.2 T2)"))


def lint_sprite(
    path: str,
    size: tuple[int, int] | None = None,
    palette=None,
    draft: str | None = None,
    min_iou: float | None = None,
    max_colors: int | None = None,
    allow_outline_black: bool = True,
    check_interior_black: bool = False,
    key_color: tuple[int, int, int] | None = None,
    check_key_fringe: bool = False,
    *,
    art_type: str | None = None,
    min_pose_match: float | None = None,
    dither_ok: bool = False,
) -> dict:
    """Run :func:`lint_image` on a PNG file and return a structured JSON-friendly report."""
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
            draft=draft_im,
            min_iou=min_iou,
            max_colors=max_colors,
            allow_outline_black=allow_outline_black,
            check_interior_black=check_interior_black,
            file_label=path,
            key_color=key_color,
            check_key_fringe=check_key_fringe,
            art_type=art_type,
            min_pose_match=min_pose_match,
            dither_ok=dither_ok,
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
        pal_arr = palette_colors(palette)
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
        interior = _interior_black_mask(rgb, op)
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
