"""mode8.parts: Painted part-label map animation, auto-rig proposals, and pixel provenance pinning.

A **part-label map** (`parts.png`) is a single-channel image the size of the master sprite in which
every pixel's integer value is a `part_id`: `0` = unassigned/background, `1..255` = a named part.
Save it as an 8-bit grayscale (`"L"`) or indexed (`"P"`, the palette index is the id) PNG. The rig
JSON maps names to ids with `"part_ids"`:

    {
      "name": "painted_biped",
      "canonical_facing": "right",
      "part_ids": {"cape_or_back": 1, "leg_l": 2, "leg_r": 3, "torso": 4, "head": 5, "front_limb": 6},
      "parts": {"leg_l": {"pivot_y": 0.69}, "leg_r": {"pivot_y": 0.69}},
      "frames": {
        "idle":   {"ops": [{"part": "leg_l"}, {"part": "leg_r"}, {"part": "torso"}, {"part": "head"}]},
        "walk_0": {"ops": [{"part": "leg_l", "shear_x": -0.3, "dx": -1}, {"part": "leg_r", "shear_x": 0.3},
                           {"part": "torso", "dy": -1}, {"part": "head", "dy": -1}]}
      }
    }

Unlike the box rigs of `mode8.anim`, an op moves ONLY the master pixels painted with its part id,
so parts can have any shape (a cape wrapping behind a leg, a sword crossing the torso). A part with
an explicit `"box"` but no painted pixels falls back to the box region. Every frame is composited
from the outline-stripped master (interior blacks such as eyes are kept) and re-inked with one
crisp 1px outer outline, so frames never introduce a color that the master does not contain.

Pixel provenance: `pin_mask_from_diff` records which pixels a human hand-painted between two
versions of a sprite, and `apply_pinned_pixels` puts those pixels back after any regeneration.
"""
from __future__ import annotations

import copy

import numpy as np
from PIL import Image

from .errors import InputError
from . import _fsio
from .anim import (
    BAND_RIGS,
    RIG_ANIMATIONS,
    RIG_CANONICAL_FACING,
    RIGS,
    _BLACK,
    _INK,
    _ink,
    _paint_part_pixels,
    _part_seam_info,
    _seal_part_seams,
    _select_frames,
    _strip_outline,
    infer_animations,
    own_outline_color,
    validate_rig_spec,
)

# Part order for the humanoid family doubles as the id order and back-to-front paint order.
HUMANOID_PARTS = ("cape_or_back", "leg_l", "leg_r", "torso", "head", "front_limb")

# Distinct, saturated overlay colors (id 1 -> first entry). Ids beyond the table get a hashed hue.
_OVERLAY_COLORS = (
    (230, 60, 60), (60, 160, 230), (250, 200, 40), (70, 200, 90), (190, 90, 220), (250, 130, 30),
    (40, 210, 200), (240, 100, 170), (150, 200, 40), (120, 120, 250), (200, 150, 100), (255, 255, 255),
    (100, 60, 200), (0, 140, 110), (180, 30, 90), (130, 130, 130),
)


def part_color(part_id: int) -> tuple[int, int, int]:
    """Stable overlay color for a part id (0 is black / unassigned)."""
    if part_id <= 0:
        return (0, 0, 0)
    if part_id <= len(_OVERLAY_COLORS):
        return _OVERLAY_COLORS[part_id - 1]
    h = (part_id * 2654435761) & 0xFFFFFF
    return (64 + (h & 0x7F) + 64 * ((h >> 7) & 1), 64 + ((h >> 8) & 0xBF), 64 + ((h >> 16) & 0xBF))


def make_legend(part_ids: dict[str, int], rig: str | None = None) -> dict:
    """Build `{"id_to_name", "name_to_id", "colors"}` from a `{name: id}` mapping."""
    name_to_id = {str(k): int(v) for k, v in part_ids.items()}
    for name, pid in name_to_id.items():
        if not 1 <= pid <= 255:
            raise InputError(f"part '{name}' id {pid} must be in 1..255 (0 means unassigned)")
    if len(set(name_to_id.values())) != len(name_to_id):
        raise InputError(f"part ids must be unique, got {name_to_id}")
    legend = {
        "id_to_name": {pid: name for name, pid in name_to_id.items()},
        "name_to_id": name_to_id,
        "colors": {pid: list(part_color(pid)) for pid in name_to_id.values()},
    }
    if rig is not None:
        legend["rig"] = rig
    return legend


# ---------------------------------------------------------------------------
# Built-in proportional part bands + frame ops (canonical facing; boxes are ratios)
# ---------------------------------------------------------------------------
# Labels are painted in list order, later entries overwriting earlier ones, so every opaque master
# pixel gets exactly one part id. Frame ops then composite parts back-to-front.

def _humanoid_ops(cape, ll, lr, body_dy=0, body_dx=0, head_dy=None, arm=(0, 0, 0.0)):
    head_dy = body_dy if head_dy is None else head_dy
    return {"ops": [
        {"part": "cape_or_back", "shear_x": cape, "dy": body_dy, "dx": body_dx},
        {"part": "leg_l", "shear_x": ll[0], "dx": ll[1], "dy": ll[2]},
        {"part": "leg_r", "shear_x": lr[0], "dx": lr[1], "dy": lr[2]},
        {"part": "torso", "dy": body_dy, "dx": body_dx},
        {"part": "head", "dy": head_dy, "dx": body_dx},
        {"part": "front_limb", "dx": body_dx + arm[0], "dy": body_dy + arm[1], "shear_x": arm[2]},
    ]}


def _quad_ops(bdy, tdy, fl, fr, br, bl, head=(0, 0)):
    return {"ops": [
        {"part": "leg_fr", "shear_x": fr[0], "dx": fr[1], "dy": fr[2]},
        {"part": "leg_br", "shear_x": br[0], "dx": br[1], "dy": br[2]},
        {"part": "leg_fl", "shear_x": fl[0], "dx": fl[1], "dy": fl[2]},
        {"part": "leg_bl", "shear_x": bl[0], "dx": bl[1], "dy": bl[2]},
        {"part": "torso", "dy": bdy},
        {"part": "tail", "dy": bdy + tdy},
        {"part": "head", "dx": head[0], "dy": bdy + head[1]},
    ]}


_BUILTIN: dict[str, dict] = {
    "humanoid": {
        "bands": [
            ("cape_or_back", [0.0, 0.33, 0.40, 0.69]),
            ("torso", [0.40, 0.33, 0.72, 0.69]),
            ("front_limb", [0.72, 0.33, 1.0, 0.69]),
            ("head", [0.0, 0.0, 1.0, 0.33]),
            ("leg_l", [0.0, 0.69, 0.53, 1.0]),
            ("leg_r", [0.53, 0.69, 1.0, 1.0]),
        ],
        "order": HUMANOID_PARTS,
        "pivots": {"cape_or_back": 0.33, "leg_l": 0.69, "leg_r": 0.69, "front_limb": 0.33},
        "frames": {
            "idle": _humanoid_ops(0.0, (0.0, 0, 0), (0.0, 0, 0)),
            "walk_0": _humanoid_ops(-0.16, (-0.36, -1, 0), (0.34, 1, 0)),
            "walk_1": _humanoid_ops(-0.05, (0.12, 1, -1), (-0.10, -1, 0), body_dy=-1, arm=(0, 1, 0.0)),
            "walk_2": _humanoid_ops(-0.20, (0.40, 2, 0), (-0.38, -2, 0), arm=(0, -1, 0.0)),
            "walk_3": _humanoid_ops(-0.08, (-0.12, 0, 0), (0.12, 0, -1), body_dy=-1),
            "jump": _humanoid_ops(-0.36, (-0.24, 0, -3), (0.28, 1, -4), body_dy=-2, arm=(0, -1, 0.0)),
            "windup": _humanoid_ops(-0.10, (-0.28, -1, 0), (0.22, 1, 0), arm=(-2, -3, -0.2)),
            "attack": _humanoid_ops(-0.26, (-0.38, -2, 0), (0.34, 2, 0), body_dx=1, body_dy=1, arm=(2, 0, 0.0)),
            "hurt": _humanoid_ops(0.10, (-0.15, 0, -2), (0.25, 1, -2), body_dx=-1, body_dy=-1, arm=(0, -2, 0.0)),
        },
    },
    "quadruped": {
        "bands": [
            ("torso", [0.0, 0.0, 1.0, 0.61]),
            ("head", [0.0, 0.0, 0.30, 0.61]),
            ("tail", [0.85, 0.0, 1.0, 0.61]),
            ("leg_fl", [0.0, 0.61, 0.36, 1.0]),
            ("leg_fr", [0.36, 0.61, 0.50, 1.0]),
            ("leg_br", [0.50, 0.61, 0.78, 1.0]),
            ("leg_bl", [0.78, 0.61, 1.0, 1.0]),
        ],
        "order": ("leg_fr", "leg_br", "leg_fl", "leg_bl", "torso", "tail", "head"),
        "pivots": {"leg_fl": 0.61, "leg_fr": 0.61, "leg_br": 0.61, "leg_bl": 0.61},
        "frames": {
            "idle": _quad_ops(0, 0, (0, 0, 0), (0, 0, 0), (0, 0, 0), (0, 0, 0)),
            "run_0": _quad_ops(-1, 1, (-0.52, -2, -1), (-0.24, -1, 0), (0.20, 0, 0), (0.42, 1, -1)),
            "run_1": _quad_ops(0, 0, (0.24, 1, 0), (0.38, 2, 0), (-0.20, -1, 0), (-0.34, -2, 0)),
            "run_2": _quad_ops(0, -1, (0.42, 2, -1), (0.10, 0, 0), (-0.10, 0, 0), (-0.42, -2, -1)),
            "run_3": _quad_ops(-1, 0, (-0.34, -1, -2), (-0.14, 0, -1), (0.14, 0, -1), (0.34, 1, -2)),
        },
    },
    "boss_quadruped": {
        "bands": [
            ("torso", [0.0, 0.0, 1.0, 0.65]),
            ("head", [0.0, 0.0, 0.52, 0.50]),
            ("tail", [0.88, 0.0, 1.0, 0.65]),
            ("leg_fl", [0.0, 0.65, 0.36, 1.0]),
            ("leg_fr", [0.36, 0.65, 0.51, 1.0]),
            ("leg_br", [0.51, 0.65, 0.72, 1.0]),
            ("leg_bl", [0.72, 0.65, 1.0, 1.0]),
        ],
        "order": ("leg_fr", "leg_br", "leg_fl", "leg_bl", "torso", "tail", "head"),
        "pivots": {"leg_fl": 0.65, "leg_fr": 0.65, "leg_br": 0.65, "leg_bl": 0.65},
        "frames": {
            "idle": _quad_ops(0, 0, (0, 0, 0), (0, 0, 0), (0, 0, 0), (0, 0, 0)),
            "idle_1": _quad_ops(1, 0, (0, 0, 0), (0, 0, 0), (0, 0, 0), (0, 0, 0), head=(0, 0)),
            "charge_0": _quad_ops(1, 0, (-0.30, -2, -2), (0, 0, 0), (0, 0, 0), (0.15, 1, 0), head=(-3, 3)),
            "charge_1": _quad_ops(-1, 0, (-0.42, -3, -3), (-0.18, -1, -1), (0.22, 1, -1), (0.38, 2, -2), head=(-4, 5)),
            "charge_2": _quad_ops(1, 0, (0.22, 2, 0), (0.32, 2, 0), (-0.28, -2, 0), (-0.20, -1, 0), head=(-4, 4)),
            "charge_3": _quad_ops(0, 0, (0.36, 3, -1), (0.10, 1, 0), (-0.35, -2, -2), (-0.15, -1, -1), head=(-3, 3)),
            "cast": _quad_ops(-2, -1, (-0.28, -2, -5), (-0.12, -1, -3), (0.08, 0, 0), (0.12, 1, 0), head=(1, -2)),
        },
    },
    "flyer": {
        "bands": [
            ("body", [0.0, 0.0, 1.0, 1.0]),
            ("wing_l", [0.0, 0.0, 0.30, 0.75]),
            ("wing_r", [0.70, 0.0, 1.0, 0.75]),
        ],
        "order": ("wing_l", "wing_r", "body"),
        "pivots": {},
        "frames": {
            "idle": {"ops": [{"part": "wing_l"}, {"part": "wing_r"}, {"part": "body"}]},
            "idle_1": {"ops": [{"part": "wing_l", "dy": -1}, {"part": "wing_r", "dy": -1}, {"part": "body", "dy": -1}]},
            "flare": {"ops": [{"part": "wing_l", "dy": -2, "dx": -1}, {"part": "wing_r", "dy": -2, "dx": 1},
                              {"part": "body"}]},
        },
    },
}

# The blob squashes and stretches as one piece in `mode8.anim`; painted, it is a single body part.
_BUILTIN["blob"] = {
    "bands": [("body", [0.0, 0.0, 1.0, 1.0])],
    "order": ("body",),
    "pivots": {},
    "frames": {
        "idle": {"ops": [{"part": "body"}]},
        "idle_1": {"ops": [{"part": "body", "dy": 1}]},
    },
}

# The topdown / mech / vehicle rigs share their bands + ops with `mode8.anim.BAND_RIGS` (one source
# of truth): the bands tile the whole sprite, so every opaque pixel gets a part id.
for _rig, _band_spec in BAND_RIGS.items():
    _BUILTIN[_rig] = copy.deepcopy(_band_spec)


def builtin_part_ids(rig: str) -> dict[str, int]:
    """Return the stable `{part_name: part_id}` mapping of a built-in rig."""
    if rig not in _BUILTIN:
        raise InputError(f"unknown rig '{rig}'; choose from {', '.join(RIGS)}", param="rig")
    return {name: i + 1 for i, name in enumerate(_BUILTIN[rig]["order"])}


def _parts_animations(rig: str, frames: list[str]) -> dict:
    """The rig's animation table restricted to the frames this painted-parts rig draws (the parts
    rigs keep the Mode 8 1.0 frame sets; the built-in `anim` rigs pose more keys)."""
    out: dict = {}
    for aname, anim in RIG_ANIMATIONS.get(rig, {}).items():
        seq = [f for f in anim["frames"] if f in frames]
        if seq:
            out[aname] = {"frames": seq, "fps": anim["fps"], "loop": anim["loop"]}
            if anim.get("durations") and seq == list(anim["frames"]):
                # the whole sequence is drawn: keep its ticks (a cut-down 1.0 sequence plays evenly)
                out[aname]["durations"] = list(anim["durations"])
    covered = {f for a in out.values() for f in a["frames"]}
    for aname, anim in infer_animations([f for f in frames if f not in covered]).items():
        out.setdefault(aname, anim)
    return out


def builtin_parts_rig_spec(rig: str) -> dict:
    """Return the built-in parts rig of `rig` as a JSON-ready rig spec (with `part_ids`)."""
    ids = builtin_part_ids(rig)
    b = _BUILTIN[rig]
    canonical = RIG_CANONICAL_FACING[rig]
    spec = {
        "name": f"{rig}_parts",
        "canonical_facing": canonical or "right",
        "units": "ratio",
        "fps": 8,
        "part_ids": ids,
        "parts": {name: ({"pivot_y": b["pivots"][name]} if name in b["pivots"] else {}) for name in ids},
        "frames": copy.deepcopy(b["frames"]),
        "animations": _parts_animations(rig, list(b["frames"])),
    }
    if canonical is None:
        spec["facing_free"] = True
    return spec


def _flip_needed(canonical: str | None, facing: str | None) -> bool:
    return canonical is not None and facing is not None and facing != canonical


def default_parts_map(master: Image.Image, rig: str = "humanoid", facing: str = "right") -> tuple[Image.Image, dict]:
    """Paint a default part-label map for a master sprite from a built-in rig's proportional bands.

    Returns `(parts_map, legend)`: `parts_map` is an `"L"` image (pixel value = part id, 0 where the
    master is transparent) and `legend` is `{"id_to_name", "name_to_id", "colors", "rig"}`.
    `facing` is the direction the master faces; the bands are mirrored when it differs from the
    rig's canonical facing.
    """
    if rig not in _BUILTIN:
        raise InputError(f"unknown rig '{rig}'; choose from {', '.join(RIGS)}", param="rig")
    if facing not in (None, "left", "right"):
        raise InputError(f"facing must be 'left' or 'right', got {facing!r}", param="facing")
    master = master.convert("RGBA")
    w, h = master.size
    ids = builtin_part_ids(rig)
    flip = _flip_needed(RIG_CANONICAL_FACING[rig], facing)
    opaque = np.asarray(master)[..., 3] >= 128
    if flip:
        opaque = opaque[:, ::-1]
    labels = np.zeros((h, w), dtype=np.uint8)
    for name, (x0, y0, x1, y1) in _BUILTIN[rig]["bands"]:
        bx0, by0 = int(round(x0 * w)), int(round(y0 * h))
        bx1, by1 = int(round(x1 * w)), int(round(y1 * h))
        labels[by0:by1, bx0:bx1] = ids[name]
    labels[~opaque] = 0
    if flip:
        labels = labels[:, ::-1]
    return Image.fromarray(np.ascontiguousarray(labels), "L"), make_legend(ids, rig)


# ---------------------------------------------------------------------------
# Parts map I/O
# ---------------------------------------------------------------------------

def parts_array(parts_map: Image.Image | np.ndarray | str) -> np.ndarray:
    """Return the (H, W) uint8 part-id array of an `"L"`/`"P"` image, a path, or an array.

    RGB(A) maps are accepted too (the red channel is the id, transparent pixels are 0).
    """
    if isinstance(parts_map, np.ndarray):
        return parts_map.astype(np.uint8)
    if isinstance(parts_map, str):
        with Image.open(parts_map) as im:
            im.load()
            return parts_array(im)
    if parts_map.mode in ("L", "P"):
        return np.asarray(parts_map, dtype=np.uint8).copy()
    if parts_map.mode in ("I", "I;16", "F"):
        return np.clip(np.asarray(parts_map), 0, 255).astype(np.uint8)
    arr = np.asarray(parts_map.convert("RGBA"))
    out = arr[..., 0].copy()
    out[arr[..., 3] < 128] = 0
    return out


def save_parts_map(parts_map: Image.Image | np.ndarray, path: str, legend: dict | None = None) -> dict:
    """Save a part-label map as an 8-bit grayscale PNG (+ `<path>.json` legend when given)."""
    import os

    arr = parts_array(parts_map)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    Image.fromarray(arr, "L").save(path)
    out = {"parts_map": path, "legend": None, "part_ids": sorted(int(v) for v in np.unique(arr) if v)}
    if legend is not None:
        lp = path.rsplit(".", 1)[0] + ".json"
        _fsio.write_json(lp, _jsonable_legend(legend))
        out["legend"] = lp
    return out


def _jsonable_legend(legend: dict) -> dict:
    out = {}
    for k, v in legend.items():
        if isinstance(v, dict):
            out[k] = {str(kk): vv for kk, vv in v.items()}
        else:
            out[k] = v
    return out


def _legend_ids(legend: dict | None) -> dict[int, str]:
    if not legend:
        return {}
    if "id_to_name" in legend:
        return {int(k): v for k, v in legend["id_to_name"].items()}
    if "name_to_id" in legend:
        return {int(v): k for k, v in legend["name_to_id"].items()}
    return {}


# ---------------------------------------------------------------------------
# Auto-rig proposal
# ---------------------------------------------------------------------------

def _label_components(mask: np.ndarray) -> tuple[np.ndarray, int]:
    """4-connected component labelling of a boolean mask -> (labels int32 array, count)."""
    h, w = mask.shape
    lab = np.zeros((h, w), dtype=np.int32)
    n = 0
    for y in range(h):
        for x in range(w):
            if mask[y, x] and not lab[y, x]:
                n += 1
                lab[y, x] = n
                stack = [(y, x)]
                while stack:
                    cy, cx = stack.pop()
                    for ny, nx in ((cy + 1, cx), (cy - 1, cx), (cy, cx + 1), (cy, cx - 1)):
                        if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not lab[ny, nx]:
                            lab[ny, nx] = n
                            stack.append((ny, nx))
    return lab, n


def _fill_unlabeled(labels: np.ndarray, target: np.ndarray) -> np.ndarray:
    """Give every `target` pixel still at 0 the majority id of its labelled 4-neighbours (iterated)."""
    labels = labels.copy()
    h, w = labels.shape
    for _ in range(max(h, w)):
        todo = np.argwhere(target & (labels == 0))
        if not len(todo):
            break
        changed = False
        new = labels.copy()
        for y, x in todo:
            votes: dict[int, int] = {}
            for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                if 0 <= ny < h and 0 <= nx < w and labels[ny, nx]:
                    votes[int(labels[ny, nx])] = votes.get(int(labels[ny, nx]), 0) + 1
            if votes:
                new[y, x] = max(sorted(votes), key=lambda k: votes[k])
                changed = True
        labels = new
        if not changed:
            break
    return labels


def propose_parts_from_draft(draft: Image.Image, facing: str = "right", min_part_px: int = 3) -> tuple[Image.Image, dict]:
    """Propose a part-label map for an arbitrary 1x draft so custom drafts arrive pre-rigged.

    Opaque pixels (outer #000000 outline excluded, interior blacks kept) are split into connected
    regions of one palette color. A region that sits mostly (>= 75%) inside one vertical band
    (head < 33% of the sprite height <= body < 69% <= legs) stays whole, so part edges follow the
    painted color edges; regions straddling bands are cut along them. Each piece is then named by
    its centroid: `head`, then `cape_or_back` / `torso` / `front_limb` across the body band
    (back = away from `facing`), and `leg_l` / `leg_r` split at the leg band's center of mass.
    Pieces smaller than `min_part_px` and the outline ring adopt their neighbours' part.

    Returns `(parts_map, legend)` using the humanoid part ids, plus `legend["rig_spec"]`: a ready
    parts rig (humanoid frames restricted to the proposed parts) for `render_parts_rig`.
    """
    if facing not in ("left", "right"):
        raise InputError(f"facing must be 'left' or 'right', got {facing!r}", param="facing")
    full = draft.convert("RGBA")
    src = full.transpose(Image.FLIP_LEFT_RIGHT) if facing == "left" else full
    core = np.asarray(_strip_outline(src))
    opaque_all = np.asarray(src)[..., 3] >= 128
    solid = core[..., 3] >= 128
    h, w = solid.shape
    ids = builtin_part_ids("humanoid")
    labels = np.zeros((h, w), dtype=np.uint8)
    if solid.any():
        ys, xs = np.nonzero(solid)
        x0, x1 = xs.min(), xs.max() + 1
        y0, y1 = ys.min(), ys.max() + 1
        bw, bh = max(1, x1 - x0), max(1, y1 - y0)
        ny = (np.arange(h)[:, None] - y0 + 0.5) / bh * np.ones((1, w))
        nx = np.ones((h, 1)) * (np.arange(w)[None, :] - x0 + 0.5) / bw
        band = np.where(ny < 0.33, 0, np.where(ny < 0.69, 1, 2))

        packed = (core[..., 0].astype(np.int64) << 16) | (core[..., 1].astype(np.int64) << 8) | core[..., 2]
        pieces: list[np.ndarray] = []
        for color in np.unique(packed[solid]):
            comp_lab, n = _label_components(solid & (packed == color))
            for i in range(1, n + 1):
                comp = comp_lab == i
                counts = np.bincount(band[comp], minlength=3)
                if counts.max() >= 0.75 * counts.sum():
                    pieces.append(comp)
                else:
                    pieces.extend(comp & (band == b) for b in range(3) if counts[b])

        leg_px = solid & (band == 2)
        leg_split = float(nx[leg_px].mean()) if leg_px.any() else 0.5
        for comp in pieces:
            if comp.sum() < min_part_px:
                continue
            cy, cx = float(ny[comp].mean()), float(nx[comp].mean())
            if cy < 0.33:
                name = "head"
            elif cy >= 0.69:
                name = "leg_l" if cx < leg_split else "leg_r"
            elif cx < 0.40:
                name = "cape_or_back"
            elif cx > 0.72:
                name = "front_limb"
            else:
                name = "torso"
            labels[comp] = ids[name]
        labels = _fill_unlabeled(labels, opaque_all)
        if not labels.any():  # every piece was tiny: fall back to one torso part
            labels[opaque_all] = ids["torso"]
            labels = _fill_unlabeled(labels, opaque_all)
    labels[~opaque_all] = 0
    if facing == "left":
        labels = labels[:, ::-1]
    labels = np.ascontiguousarray(labels)

    present = {name: pid for name, pid in ids.items() if (labels == pid).any()}
    legend = make_legend(present, "humanoid")
    legend["facing"] = facing
    legend["pixel_counts"] = {name: int((labels == pid).sum()) for name, pid in present.items()}
    spec = builtin_parts_rig_spec("humanoid")
    spec["name"] = "proposed_parts"
    spec["part_ids"] = present
    spec["parts"] = {k: v for k, v in spec["parts"].items() if k in present}
    for frame in spec["frames"].values():
        frame["ops"] = [op for op in frame["ops"] if op["part"] in present]
    legend["rig_spec"] = spec
    return Image.fromarray(labels, "L"), legend


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _normalize_parts_spec(rig_spec: dict | str) -> tuple[dict, dict[str, int], set[str], dict]:
    """Validate a parts rig -> (validated spec, part_ids, parts with an explicit box, raw spec)."""
    if isinstance(rig_spec, str):
        rig_spec = builtin_parts_rig_spec(rig_spec)
    if not isinstance(rig_spec, dict):
        raise InputError("rig spec must be a JSON object or a built-in rig name", param="rig")
    raw = copy.deepcopy(rig_spec)
    part_ids = raw.get("part_ids")
    if not isinstance(part_ids, dict) or not part_ids:
        raise InputError('parts rig needs "part_ids": {"part_name": 1, ...}', param="rig")
    make_legend(part_ids)  # range / uniqueness checks
    parts = raw.get("parts") or {}
    if not isinstance(parts, dict):
        raise InputError("rig 'parts' must be an object", param="rig")
    unknown = [p for p in parts if p not in part_ids and "box" not in (parts[p] or {})]
    if unknown:
        raise InputError(f"parts {unknown} have neither a part_id nor a box", param="rig")
    boxed = {p for p, v in parts.items() if isinstance(v, dict) and "box" in v}
    vparts: dict[str, dict] = {}
    for name in list(part_ids) + [p for p in parts if p not in part_ids]:
        entry = dict(parts.get(name) or {})
        if "box" not in entry:
            entry["box"] = [0.0, 0.0, 1.0, 1.0]  # placeholder for validation only
        vparts[name] = entry
    vspec = {k: v for k, v in raw.items() if k not in ("part_ids", "facing_free")}
    vspec["parts"] = vparts
    spec = validate_rig_spec(vspec)
    if spec["units"] is None:  # placeholder boxes must not flip ratio/px auto-detection
        explicit = [v for p in boxed for v in spec["parts"][p]["box"]]
        pivots = [v for v in (parts.get(p, {}).get("pivot_y") for p in parts) if v is not None]
        spec["units"] = "px" if max(explicit + pivots + [0.0]) > 1.0 else "ratio"
    return spec, {k: int(v) for k, v in part_ids.items()}, boxed, raw


def _paint(core: np.ndarray, frame: np.ndarray, sel: np.ndarray, pivot: int, shear_x: float, dx: int, dy: int) -> None:
    """Copy selected opaque core pixels into `frame` with per-row shear + offset (1px border kept free)."""
    _paint_part_pixels(core, frame, sel, pivot, shear_x, dx, dy)


def render_parts_rig(
    master: Image.Image,
    parts_map: Image.Image | np.ndarray | str,
    rig_spec: dict | str,
    facing: str | None = None,
    frames_filter: list[str] | None = None,
) -> tuple[dict[str, Image.Image], dict]:
    """Render zero-boiling frames by moving only the master pixels painted with each part id.

    `rig_spec` is a parts rig (see the module docstring) or a built-in rig name. Each frame op
    shears/offsets the pixels labelled with its part's id around the part pivot (`pivot_y`, else
    the top row of the part's label pixels); a part with no label pixels but an explicit `box`
    falls back to that box region. Ops composite in order onto the outline-stripped master, tiny
    inter-part joint cracks are sealed from the bordering master pixels, and the frame gets a
    fresh 1px outer outline in the master's outline color. Returns `(frames, rig_meta)` like
    `mode8.anim.animate_image`.
    """
    if facing not in (None, "left", "right"):
        raise InputError(f"facing must be 'left' or 'right', got {facing!r}", param="facing")
    spec, part_ids, boxed, raw = _normalize_parts_spec(rig_spec)
    facing_free = bool(raw.get("facing_free"))
    canonical = None if facing_free else spec["canonical_facing"]
    master = master.convert("RGBA")
    labels = parts_array(parts_map)
    if labels.shape != (master.height, master.width):
        raise InputError(f"parts map is {labels.shape[1]}x{labels.shape[0]}, master is {master.width}x{master.height}", param="parts")
    token = _INK.set(own_outline_color(master) or _BLACK)
    try:
        flip = _flip_needed(canonical, facing)
        src = master.transpose(Image.FLIP_LEFT_RIGHT) if flip else master
        if flip:
            labels = np.ascontiguousarray(labels[:, ::-1])
        core = np.asarray(_strip_outline(src)).copy()
        solid = core[..., 3] >= 128
        w, h = src.size
        as_px = spec["units"] == "px"

        def _px(v: float, size: int) -> int:
            return int(round(v if as_px else v * size))

        selections: dict[str, np.ndarray] = {}
        tops: dict[str, int] = {}
        fallback: list[str] = []
        counts: dict[str, int] = {}
        part_num: dict[str, int] = {}
        part_id_map = np.zeros((h, w), dtype=np.int32)
        for pid, name in enumerate(spec["parts"], start=1):
            sel = (labels == part_ids[name]) & solid if name in part_ids else np.zeros_like(solid)
            if not sel.any() and name in boxed:
                bx = spec["parts"][name]["box"]
                x0, y0, x1, y1 = _px(bx[0], w), _px(bx[1], h), _px(bx[2], w), _px(bx[3], h)
                sel = np.zeros_like(solid)
                sel[max(0, y0):max(0, y1), max(0, x0):max(0, x1)] = True
                sel &= solid
                fallback.append(name)
                tops[name] = y0
            elif sel.any():
                tops[name] = int(np.nonzero(sel.any(axis=1))[0][0])
            else:
                tops[name] = 0
            selections[name] = sel
            counts[name] = int(sel.sum())
            part_num[name] = pid
            part_id_map[sel] = pid
        seam_edges, vert_adj = _part_seam_info(part_id_map)

        available = list(spec["frames"])
        animations = spec.get("animations") or infer_animations(available, spec["fps"])
        wanted = _select_frames(available, animations, frames_filter)

        frames: dict[str, Image.Image] = {}
        for fname in wanted:
            f = np.zeros_like(core)
            frame_pid = np.zeros((h, w), dtype=np.int32)
            frame_src_y = np.full((h, w), -1, dtype=np.int32)
            frame_moved = np.zeros((h, w), dtype=bool)
            landed_x = np.full((h, w), -1, dtype=np.int32)
            landed_y = np.full((h, w), -1, dtype=np.int32)
            landed_order = np.full((h, w), -1, dtype=np.int32)
            for step, op in enumerate(spec["frames"][fname]["ops"], start=1):
                name = op["part"]
                pv = op.get("pivot_y", spec["parts"][name].get("pivot_y"))
                pivot = tops[name] if pv is None else _px(pv, h)
                _paint_part_pixels(
                    core, f, selections[name], pivot, op["shear_x"], op["dx"], op["dy"],
                    pid=part_num[name], order=step, frame_pid=frame_pid, frame_src_y=frame_src_y,
                    frame_moved=frame_moved, landed_x=landed_x, landed_y=landed_y, landed_order=landed_order,
                )
            if not (f[..., 3] >= 128).any():
                raise InputError(f"frame '{fname}' is empty: its parts cover no labelled opaque master pixels")
            _seal_part_seams(
                core, part_id_map, f, frame_pid, frame_src_y, frame_moved,
                seam_edges, vert_adj, landed_x, landed_y, landed_order,
            )
            im = _ink(Image.fromarray(f, "RGBA"))
            frames[fname] = im.transpose(Image.FLIP_LEFT_RIGHT) if flip else im
    finally:
        _INK.reset(token)

    kept = set(frames)
    anims_out = {}
    for aname, anim in animations.items():
        seq = [f for f in anim["frames"] if f in kept]
        if seq:
            anims_out[aname] = {"frames": seq, "fps": anim["fps"], "loop": anim["loop"]}
            ticks = anim.get("durations")
            if isinstance(ticks, list) and seq == list(anim["frames"]) and any(t != 1 for t in ticks):
                anims_out[aname]["durations"] = list(ticks)  # the whole held sequence was drawn
    unlabeled = int((solid & (labels == 0)).sum())
    rig_meta = {
        "rig": spec["name"],
        "custom": True,
        "parts_rig": True,
        "facing": (facing or canonical) if canonical else None,
        "canonical_facing": canonical,
        "size": [master.width, master.height],
        "frames": list(frames),
        "animations": anims_out,
        "part_pixels": counts,
        "fallback_parts": fallback,
        "unlabeled_pixels": unlabeled,
    }
    return frames, rig_meta


def render_parts_overlay(parts_map: Image.Image | np.ndarray | str, legend: dict | None = None, alpha: int = 160) -> Image.Image:
    """Render a crisp semi-transparent RGBA overlay coloring each part id (0 stays transparent)."""
    labels = parts_array(parts_map)
    h, w = labels.shape
    out = np.zeros((h, w, 4), dtype=np.uint8)
    colors = {}
    if legend and legend.get("colors"):
        colors = {int(k): tuple(int(c) for c in v[:3]) for k, v in legend["colors"].items()}
    for pid in np.unique(labels):
        pid = int(pid)
        if pid == 0:
            continue
        out[labels == pid] = (*colors.get(pid, part_color(pid)), alpha)
    return Image.fromarray(out, "RGBA")


# ---------------------------------------------------------------------------
# Pixel provenance & pinning
# ---------------------------------------------------------------------------

def pin_array(pin_mask: Image.Image | np.ndarray | str | None, size: tuple[int, int] | None = None) -> np.ndarray | None:
    """Boolean (H, W) pin array: alpha >= 128 for images with alpha, else luminance >= 128."""
    if pin_mask is None:
        return None
    if isinstance(pin_mask, np.ndarray):
        arr = pin_mask.astype(bool) if pin_mask.ndim == 2 else pin_mask[..., -1] >= 128
    else:
        if isinstance(pin_mask, str):
            with Image.open(pin_mask) as im:
                im.load()
                pin_mask = im.copy()
        if pin_mask.mode in ("RGBA", "LA", "PA") or (pin_mask.mode == "P" and "transparency" in pin_mask.info):
            arr = np.asarray(pin_mask.convert("RGBA"))[..., 3] >= 128
        else:
            arr = np.asarray(pin_mask.convert("L")) >= 128
    if size is not None and arr.shape != (size[1], size[0]):
        raise InputError(f"pin mask is {arr.shape[1]}x{arr.shape[0]}, expected {size[0]}x{size[1]}")
    return arr


def _pin_image(arr: np.ndarray) -> Image.Image:
    out = np.zeros((*arr.shape, 4), dtype=np.uint8)
    out[arr] = (255, 255, 255, 255)
    return Image.fromarray(out, "RGBA")


def pin_mask_from_diff(before: Image.Image, after: Image.Image, existing_pins: Image.Image | None = None) -> Image.Image:
    """Mark every pixel that differs between `before` and `after` as pinned `(255, 255, 255, 255)`.

    Two pixels that are both transparent (alpha < 128) count as equal whatever their RGB. The
    result is merged (OR) with `existing_pins`; unpinned pixels are `(0, 0, 0, 0)`.
    """
    a = np.asarray(before.convert("RGBA")).astype(np.int16)
    b = np.asarray(after.convert("RGBA")).astype(np.int16)
    if a.shape != b.shape:
        raise InputError(f"before is {a.shape[1]}x{a.shape[0]} but after is {b.shape[1]}x{b.shape[0]}")
    ta, tb = a[..., 3] < 128, b[..., 3] < 128
    changed = (ta != tb) | (~ta & ~tb & (a[..., :3] != b[..., :3]).any(axis=-1))
    prev = pin_array(existing_pins, (a.shape[1], a.shape[0]))
    if prev is not None:
        changed |= prev
    return _pin_image(changed)


def apply_pinned_pixels(generated: Image.Image, original: Image.Image, pin_mask: Image.Image | None) -> Image.Image:
    """Composite `original` pixels back onto `generated` wherever `pin_mask` alpha >= 128."""
    gen = np.array(generated.convert("RGBA"))
    pins = pin_array(pin_mask, generated.size)
    if pins is None or not pins.any():
        return Image.fromarray(gen, "RGBA")
    orig = np.asarray(original.convert("RGBA"))
    if orig.shape != gen.shape:
        raise InputError(f"original is {orig.shape[1]}x{orig.shape[0]}, generated is {gen.shape[1]}x{gen.shape[0]}")
    gen[pins] = orig[pins]
    return Image.fromarray(gen, "RGBA")
