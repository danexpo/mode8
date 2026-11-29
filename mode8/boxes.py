"""mode8.boxes: Gameplay metadata (pivots, hurtboxes, hitboxes, collision polygons) + playable Godot 4 scenes.

Every frame of a sprite set shares ONE feet pivot taken from the reference master (the `idle`
frame by default): `pivot = [cx, bottom_y]`, where `bottom_y` is one past the last opaque row, so
an `AnimatedSprite2D` with `centered = false` and `offset = Vector2(-cx, -bottom_y)` stands exactly
on its node origin in every frame (no foot sliding between animations).

Per frame we derive:

  * a **hurtbox** (the damageable body): the bounds of the body/head/torso pixels of a painted
    part-label map when one is given, else a 1px-inset core box of the opaque pixels (the outer
    outline is trimmed so touching sprites do not register hits on ink alone);
  * a **hitbox** (the damaging strike), only on active attack frames (`attack`, `fire`, `cast`,
    `flare`, `slash`, `strike`; never `windup`): the bounds of the weapon/front-arm/cannon part
    pixels when a part map is given, else a leading-edge strike box on the facing side.

`collision_polygon` is a convex hull of the opaque pixel corners simplified to a few vertices, ready
for a `CollisionPolygon2D`. `build_godot_scene` turns it all into a drop-in `.tscn`: a
`CharacterBody2D` with the `AnimatedSprite2D`, a body `CollisionShape2D`, a `Hitbox` `Area2D` whose
shape is disabled by default, and an `AnimationPlayer` whose attack animations drive the sprite
frame and switch the hitbox on exactly on the active frames.

All coordinates are sprite-local pixels (origin = top-left of the frame) unless stated otherwise;
boxes are `{"x", "y", "w", "h"}` dicts. Pure Pillow + NumPy + stdlib.
"""
from __future__ import annotations

import json
import os
import re

import numpy as np
from PIL import Image

from .errors import InputError
from . import _fsio

HITBOX_ANIM_PREFIXES = ("attack", "fire", "cast", "flare", "slash", "strike")

# Part names (exact, or as a `<name>_...` prefix) treated as the damageable body / the damaging limb.
BODY_PART_NAMES = ("torso", "body", "head", "chest", "hull", "core", "cockpit")
WEAPON_PART_NAMES = ("arm_f", "weapon", "cannon", "sword", "whip", "wing_r", "muzzle", "front_limb", "arm_front")

_ALPHA_MIN = 128
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


# ---------------------------------------------------------------------------
# Pixel helpers
# ---------------------------------------------------------------------------

def _opaque(im: Image.Image) -> np.ndarray:
    return np.asarray(im.convert("RGBA"))[..., 3] >= _ALPHA_MIN


def _mask_bbox(mask: np.ndarray) -> tuple[int, int, int, int] | None:
    """`(x0, y0, x1, y1)` (exclusive end) of the True pixels of a 2D mask, or None."""
    if mask is None or not mask.any():
        return None
    ys = np.flatnonzero(mask.any(axis=1))
    xs = np.flatnonzero(mask.any(axis=0))
    return int(xs[0]), int(ys[0]), int(xs[-1]) + 1, int(ys[-1]) + 1


def _box(x0: int, y0: int, x1: int, y1: int) -> dict | None:
    w, h = int(x1) - int(x0), int(y1) - int(y0)
    if w <= 0 or h <= 0:
        return None
    return {"x": int(x0), "y": int(y0), "w": w, "h": h}


def _parts_for(im: Image.Image, parts_arr: np.ndarray | None) -> np.ndarray | None:
    """Return `parts_arr` as a uint8 (H, W) array when it matches `im`, else None."""
    if parts_arr is None:
        return None
    arr = np.asarray(parts_arr)
    if arr.ndim != 2 or arr.shape != (im.height, im.width):
        return None
    return arr.astype(np.uint8, copy=False)


def _part_mask(parts: np.ndarray, ids) -> np.ndarray | None:
    ids = [int(i) for i in (ids or ()) if 0 < int(i) <= 255]
    if not ids:
        return None
    mask = np.isin(parts, np.asarray(ids, dtype=np.uint8))
    return mask if mask.any() else None


# ---------------------------------------------------------------------------
# Pivot / hurtbox / hitbox
# ---------------------------------------------------------------------------

def pivot_from_master(im: Image.Image) -> list[int]:
    """Feet pivot `[cx, bottom_y]` of the opaque pixels (`alpha >= 128`).

    `cx` is the horizontal center of the opaque bounds and `bottom_y` is one past the last opaque
    row, so drawing the sprite at offset `(-cx, -bottom_y)` plants its feet on `(0, 0)`. A fully
    transparent image falls back to `[width // 2, height]`.
    """
    bb = _mask_bbox(_opaque(im))
    if bb is None:
        return [int(im.width // 2), int(im.height)]
    x0, _y0, x1, y1 = bb
    return [int(round((x0 + x1) / 2.0)), int(y1)]


def hurtbox_from_image(
    im: Image.Image,
    parts_arr: np.ndarray | None = None,
    body_part_ids: set[int] | None = None,
) -> dict | None:
    """Damageable body box `{"x", "y", "w", "h"}` of a frame, or None when it is empty.

    With a part-label map (`parts_arr`, same size as `im`) and `body_part_ids` that cover pixels,
    the box bounds the body/head/torso pixels only (detached weapons, projectiles and capes are
    left out). Otherwise it is the opaque bounds inset by the 1px outer outline on each axis that
    is at least 6px long.
    """
    opaque = _opaque(im)
    parts = _parts_for(im, parts_arr)
    if parts is not None:
        body = _part_mask(parts, body_part_ids)
        if body is not None:
            on_frame = body & opaque
            bb = _mask_bbox(on_frame if on_frame.any() else body)
            if bb is not None:
                return _box(*bb)
    bb = _mask_bbox(opaque)
    if bb is None:
        return None
    x0, y0, x1, y1 = bb
    if x1 - x0 >= 6:
        x0, x1 = x0 + 1, x1 - 1
    if y1 - y0 >= 6:
        y0, y1 = y0 + 1, y1 - 1
    return _box(x0, y0, x1, y1)


def hitbox_from_frame(
    im: Image.Image,
    parts_arr: np.ndarray | None = None,
    weapon_part_ids: set[int] | None = None,
    facing: str | None = None,
) -> dict | None:
    """Damaging strike box `{"x", "y", "w", "h"}` of a frame, or None when the frame is empty.

    With a part-label map (`parts_arr`) and `weapon_part_ids` that cover pixels, the box bounds the
    weapon / front-arm / cannon pixels plus a 1px margin (clamped to the canvas); when the part map
    was painted on the master and the frame pushes the limb forward, the box also reaches the
    frame's opaque pixels up to 4px past the limb on the facing side. Otherwise it is a
    leading-edge strike box: the facing-side 40% of the sprite (right unless `facing == "left"`)
    over the upper-mid body, intersected with the opaque pixels and protruding 2px forward.
    """
    if facing not in (None, "left", "right"):
        raise InputError(f"facing must be 'left' or 'right', got {facing!r}")
    opaque = _opaque(im)
    w, h = im.size
    body_bb = _mask_bbox(opaque)
    parts = _parts_for(im, parts_arr)

    if parts is not None:
        weapon = _part_mask(parts, weapon_part_ids)
        if weapon is not None:
            on_frame = weapon & opaque
            x0, y0, x1, y1 = _mask_bbox(on_frame if on_frame.any() else weapon)
            left = facing == "left"
            if facing is None and body_bb is not None:
                left = (x0 + x1) < (body_bb[0] + body_bb[2])
            rows = opaque[y0:y1]
            if left:
                cols = np.flatnonzero(rows[:, max(0, x0 - 4):x0].any(axis=0))
                if cols.size:
                    x0 = max(0, x0 - 4) + int(cols[0])
            else:
                cols = np.flatnonzero(rows[:, x1:min(w, x1 + 4)].any(axis=0))
                if cols.size:
                    x1 = x1 + int(cols[-1]) + 1
            return _box(max(0, x0 - 1), max(0, y0 - 1), min(w, x1 + 1), min(h, y1 + 1))

    if body_bb is None:
        return None
    bx0, by0, bx1, by1 = body_bb
    bw, bh = bx1 - bx0, by1 - by0
    reach = max(1, int(round(bw * 0.4)))
    ry0 = by0 + int(round(bh * 0.2))
    ry1 = max(ry0 + 1, by0 + int(round(bh * 0.65)))
    if facing == "left":
        rx0, rx1 = bx0, bx0 + reach
    else:
        rx0, rx1 = bx1 - reach, bx1
    region = np.zeros_like(opaque)
    region[ry0:ry1, rx0:rx1] = True
    bb = _mask_bbox(region & opaque)
    if bb is None:  # nothing opaque in the band: a thin box straddling the leading edge
        bb = (bx0, ry0, min(bx1, bx0 + 2), ry1) if facing == "left" else (max(bx0, bx1 - 2), ry0, bx1, ry1)
    x0, y0, x1, y1 = bb
    if facing == "left":
        x0 -= 2
    else:
        x1 += 2
    return _box(max(0, x0), max(0, y0), min(w, x1), min(h, y1))


# ---------------------------------------------------------------------------
# Collision polygon
# ---------------------------------------------------------------------------

def _cross(o, a, b) -> int:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _convex_hull(points: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Andrew's monotone chain; collinear points dropped; counter-clockwise in y-up terms."""
    pts = sorted(set(points))
    if len(pts) <= 2:
        return pts
    lower: list[tuple[int, int]] = []
    for p in pts:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[int, int]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _simplify_convex(hull: list[tuple[int, int]], max_points: int) -> list[tuple[int, int]]:
    """Drop the vertex spanning the smallest triangle until at most `max_points` remain."""
    pts = list(hull)
    while len(pts) > max_points:
        n = len(pts)
        areas = [abs(_cross(pts[i - 1], pts[i], pts[(i + 1) % n])) for i in range(n)]
        pts.pop(int(np.argmin(areas)))
    return pts


def collision_polygon(im: Image.Image, max_points: int = 8) -> list[list[int]]:
    """Convex collision polygon `[[x, y], ...]` (sprite-local pixels) of the opaque pixels.

    The hull covers the pixel corners (so a single pixel is a 1x1 square) and is simplified to at
    most `max_points` (>= 3) vertices with no collinear or repeated points, a valid
    `CollisionPolygon2D.polygon`. An empty image returns `[]`.
    """
    max_points = max(3, int(max_points))
    opaque = _opaque(im)
    rows = np.flatnonzero(opaque.any(axis=1))
    if rows.size == 0:
        return []
    pts: list[tuple[int, int]] = []
    for y in rows:
        xs = np.flatnonzero(opaque[y])
        xl, xr = int(xs[0]), int(xs[-1]) + 1
        y = int(y)
        pts += [(xl, y), (xl, y + 1), (xr, y), (xr, y + 1)]
    hull = _simplify_convex(_convex_hull(pts), max_points)
    return [[int(x), int(y)] for x, y in hull]


# ---------------------------------------------------------------------------
# Whole sprite sets
# ---------------------------------------------------------------------------

def _legend_name_ids(legend: dict | None) -> dict[str, int]:
    if not legend:
        return {}
    if legend.get("name_to_id"):
        return {str(k): int(v) for k, v in legend["name_to_id"].items()}
    if legend.get("id_to_name"):
        return {str(v): int(k) for k, v in legend["id_to_name"].items()}
    if legend.get("part_ids"):
        return {str(k): int(v) for k, v in legend["part_ids"].items()}
    return {}


def _ids_matching(name_ids: dict[str, int], names: tuple[str, ...]) -> set[int]:
    out = set()
    for pname, pid in name_ids.items():
        low = pname.lower()
        if any(low == n or low.startswith(n + "_") for n in names):
            out.add(int(pid))
    return out


def _load_parts(parts_path: str | None, size: tuple[int, int]) -> np.ndarray | None:
    if not parts_path or not os.path.isfile(parts_path):
        return None
    try:
        from .parts import parts_array

        arr = parts_array(parts_path)
    except ImportError:  # pragma: no cover - parts ships with mode8
        with Image.open(parts_path) as pim:
            arr = np.asarray(pim.convert("L"), dtype=np.uint8).copy()
    if arr.shape != (size[1], size[0]):
        return None
    return arr


def _load_legend(parts_path: str | None) -> dict | None:
    if not parts_path:
        return None
    lp = parts_path.rsplit(".", 1)[0] + ".json"
    if not os.path.isfile(lp):
        return None
    try:
        with open(lp, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _is_windup(name: str) -> bool:
    return "windup" in name.lower()


def _anim_frames(anim) -> list[str]:
    if isinstance(anim, dict):
        return [str(f) for f in anim.get("frames") or []]
    if isinstance(anim, (list, tuple)):
        return [str(f) for f in anim]
    return []


def _hitbox_frames(frame_names: list[str], animations: dict | None, prefixes: tuple[str, ...]) -> list[str]:
    prefixes = tuple(p.lower() for p in prefixes)
    active: set[str] = set()
    for aname, anim in (animations or {}).items():
        if str(aname).lower().startswith(prefixes):
            active.update(f for f in _anim_frames(anim) if not _is_windup(f))
    for f in frame_names:
        if f.lower().startswith(prefixes) and not _is_windup(f):
            active.add(f)
    return [f for f in frame_names if f in active]


def compute_frame_boxes(
    frames: dict[str, Image.Image],
    master: Image.Image | None = None,
    parts_path: str | None = None,
    parts_legend: dict | None = None,
    animations: dict | None = None,
    facing: str | None = None,
    hitbox_anims: tuple[str, ...] = HITBOX_ANIM_PREFIXES,
) -> dict:
    """Compute the shared pivot, per-frame hurtboxes/hitboxes and a collision polygon.

    The reference image is `master`, else the `idle` frame, else the first frame; its feet pivot
    is shared by every frame. `parts_path` (a part-label PNG the size of the reference, with its
    legend from `parts_legend` or the `<parts>.json` beside it) refines the boxes to the body and
    weapon parts. Hitboxes exist only on active frames: frames of animations whose name starts
    with one of `hitbox_anims` and frames named that way, never `windup` frames. Returns
    `{"pivot", "frame_size", "collision_polygon", "hitbox_frames", "frames": {name: {"hurtbox", "hitbox"}}}`.
    """
    if not frames and master is None:
        raise InputError("compute_frame_boxes needs at least one frame or a master")
    if facing not in (None, "left", "right"):
        raise InputError(f"facing must be 'left' or 'right', got {facing!r}")
    ref = master
    if ref is None:
        ref = frames["idle"] if frames.get("idle") is not None else next(iter(frames.values()))
    ref = ref.convert("RGBA")
    pivot = pivot_from_master(ref)

    parts_arr = _load_parts(parts_path, ref.size)
    legend = parts_legend if parts_legend is not None else _load_legend(parts_path)
    name_ids = _legend_name_ids(legend)
    body_ids = _ids_matching(name_ids, BODY_PART_NAMES)
    weapon_ids = _ids_matching(name_ids, WEAPON_PART_NAMES)

    names = list(frames)
    active = _hitbox_frames(names, animations, tuple(hitbox_anims))
    active_set = set(active)
    per_frame: dict[str, dict] = {}
    for fname, im in frames.items():
        im = im.convert("RGBA")
        per_frame[fname] = {
            "hurtbox": hurtbox_from_image(im, parts_arr, body_ids),
            "hitbox": hitbox_from_frame(im, parts_arr, weapon_ids, facing) if fname in active_set else None,
        }
    return {
        "pivot": pivot,
        "frame_size": [int(ref.width), int(ref.height)],
        "collision_polygon": collision_polygon(ref),
        "hitbox_frames": active,
        "frames": per_frame,
    }


# ---------------------------------------------------------------------------
# Godot 4 scene
# ---------------------------------------------------------------------------

def _gd_id(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", name)


def _gd_str(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _num(value) -> str:
    v = round(float(value), 4)
    return str(int(v)) if v == int(v) else repr(v)


def _vec(x, y) -> str:
    return f"Vector2({_num(x)}, {_num(y)})"


def _validate_name(name) -> str:
    if not isinstance(name, str) or not name.strip():
        raise InputError("scene name must be a non-empty string")
    if len(name) > 128:
        raise InputError("scene name must be at most 128 characters")
    if _CONTROL_RE.search(name):
        raise InputError("scene name must not contain newlines or control characters")
    if "/" in name or "\\" in name or name in (".", "..") or name.startswith("."):
        raise InputError(f"scene name {name!r} must not contain path separators or start with '.'")
    return name


def _validate_res_path(path) -> str:
    if not isinstance(path, str) or not path.startswith("res://") or len(path) <= len("res://"):
        raise InputError(f"spriteframes_res_path must be a res:// path, got {path!r}")
    if _CONTROL_RE.search(path) or '"' in path or "\\" in path:
        raise InputError("spriteframes_res_path must not contain quotes, backslashes or control characters")
    return path


def _normalize_scene_anims(animations: dict | None, frame_names: list[str], fps: int) -> dict[str, dict]:
    if not animations:
        from .anim import infer_animations

        animations = infer_animations(frame_names, fps)
    out: dict[str, dict] = {}
    for aname, anim in animations.items():
        seq = _anim_frames(anim)
        if not seq:
            continue
        a_fps = anim.get("fps", fps) if isinstance(anim, dict) else fps
        loop = anim.get("loop", True) if isinstance(anim, dict) else True
        out[str(aname)] = {"frames": seq, "fps": max(1, int(a_fps or fps)), "loop": bool(loop)}
    return out


def _union(boxes: list[dict]) -> dict | None:
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    x0 = min(b["x"] for b in boxes)
    y0 = min(b["y"] for b in boxes)
    x1 = max(b["x"] + b["w"] for b in boxes)
    y1 = max(b["y"] + b["h"] for b in boxes)
    return _box(x0, y0, x1, y1)


def _times(values) -> str:
    return "PackedFloat32Array(" + ", ".join(_num(v) for v in values) + ")"


def _value_track(idx: int, path: str, times: list[float], values: list[str]) -> list[str]:
    return [
        f'tracks/{idx}/type = "value"',
        f"tracks/{idx}/imported = false",
        f"tracks/{idx}/enabled = true",
        f'tracks/{idx}/path = NodePath("{path}")',
        f"tracks/{idx}/interp = 0",
        f"tracks/{idx}/loop_wrap = true",
        f"tracks/{idx}/keys = {{",
        f'"times": {_times(times)},',
        f'"transitions": {_times([1] * len(times))},',
        '"update": 1,',
        f'"values": [{", ".join(values)}]',
        "}",
    ]


def build_godot_scene(name: str, spriteframes_res_path: str, boxes: dict, animations: dict, fps: int = 8) -> str:
    """Return the text of a playable Godot 4 `.tscn` for a sprite set.

    The root `CharacterBody2D` (named after `name`, sanitized to `[A-Za-z0-9_]`) holds:

      * `AnimatedSprite2D` using the `SpriteFrames` at `spriteframes_res_path`, pixel-crisp
        (`texture_filter = 1`), `centered = false`, offset by `-pivot` so the feet sit on the origin;
      * `CollisionShape2D`: a `RectangleShape2D` covering the idle hurtbox;
      * `Hitbox` (`Area2D`) with a `CollisionShape2D` covering the active hitbox frames, disabled
        by default;
      * `AnimationPlayer` with a `RESET` animation plus one animation per hitbox-bearing animation
        (e.g. `attack`, `fire`) that plays the sprite frames and keys
        `Hitbox/CollisionShape2D:disabled` to `false` on active frames and `true` on windup/end.

    `boxes` is `compute_frame_boxes` output; `animations` is `{name: {"frames", "fps", "loop"}}`
    (inferred from frame names when empty). Shapes are pivot-relative, so the scene works when the
    sprite is mirrored by scaling the root by `(-1, 1)`.
    """
    name = _validate_name(name)
    res_path = _validate_res_path(spriteframes_res_path)
    fps = max(1, int(fps))
    frame_boxes = boxes.get("frames") or {}
    frame_names = list(frame_boxes)
    px, py = (int(v) for v in boxes.get("pivot") or [0, 0])
    anims = _normalize_scene_anims(animations, frame_names, fps)
    active = set(boxes.get("hitbox_frames") or [])

    idle = frame_boxes.get("idle") or {}
    hurt = idle.get("hurtbox")
    if hurt is None:
        hurt = next((fb.get("hurtbox") for fb in frame_boxes.values() if fb.get("hurtbox")), None)
    if hurt is None:
        fw, fh = boxes.get("frame_size") or [1, 1]
        hurt = {"x": 0, "y": 0, "w": max(1, int(fw)), "h": max(1, int(fh))}
    hit = _union([(frame_boxes.get(f) or {}).get("hitbox") for f in frame_names if f in active])
    if hit is None:
        hit = dict(hurt)

    hit_anims = [a for a, spec in anims.items() if any(f in active for f in spec["frames"])]
    default_anim = "idle" if "idle" in anims else (next(iter(anims)) if anims else None)

    anim_ids: dict[str, str] = {}
    used: set[str] = {"Animation_RESET"}
    for a in hit_anims:
        base = f"Animation_{_gd_id(a)}"
        sid, k = base, 2
        while sid in used:
            sid, k = f"{base}_{k}", k + 1
        used.add(sid)
        anim_ids[a] = sid

    # ext (1) + 2 shapes + RESET + hit animations + library, plus 1 for the scene itself.
    load_steps = 1 + 2 + 1 + len(hit_anims) + 1 + 1
    root = _gd_id(name) or "Sprite"
    lines = [
        f"[gd_scene load_steps={load_steps} format=3]",
        "",
        f'[ext_resource type="SpriteFrames" path="{_gd_str(res_path)}" id="1_frames"]',
        "",
        '[sub_resource type="RectangleShape2D" id="RectangleShape2D_body"]',
        f"size = {_vec(hurt['w'], hurt['h'])}",
        "",
        '[sub_resource type="RectangleShape2D" id="RectangleShape2D_hitbox"]',
        f"size = {_vec(hit['w'], hit['h'])}",
        "",
        '[sub_resource type="Animation" id="Animation_RESET"]',
        'resource_name = "RESET"',
        "length = 0.001",
    ]
    lines += _value_track(0, "Hitbox/CollisionShape2D:disabled", [0], ["true"])
    track = 1
    if default_anim is not None:
        lines += _value_track(track, "AnimatedSprite2D:animation", [0], [f'&"{_gd_str(default_anim)}"'])
        lines += _value_track(track + 1, "AnimatedSprite2D:frame", [0], ["0"])
    lines.append("")

    for a in hit_anims:
        spec = anims[a]
        seq, a_fps = spec["frames"], spec["fps"]
        step = 1.0 / a_fps
        length = len(seq) * step
        times = [i * step for i in range(len(seq))] + [length]
        # A frame listed as active but with no actual hitbox rect (blank/empty attack frame) keeps
        # the hitbox disabled rather than enabling the union box over empty space.
        disabled = [
            "false" if f in active and (frame_boxes.get(f) or {}).get("hitbox") else "true" for f in seq
        ] + ["true"]
        lines += [
            f'[sub_resource type="Animation" id="{anim_ids[a]}"]',
            f'resource_name = "{_gd_str(a)}"',
            f"length = {_num(length)}",
            f"step = {_num(step)}",
        ]
        if spec["loop"]:
            lines.append("loop_mode = 1")
        lines += _value_track(0, "AnimatedSprite2D:animation", [0], [f'&"{_gd_str(a)}"'])
        lines += _value_track(1, "AnimatedSprite2D:frame", times[:-1], [str(i) for i in range(len(seq))])
        lines += _value_track(2, "Hitbox/CollisionShape2D:disabled", times, disabled)
        lines.append("")

    lib = ['"RESET": SubResource("Animation_RESET")'] + [
        f'"{_gd_str(a)}": SubResource("{anim_ids[a]}")' for a in hit_anims
    ]
    lines += [
        '[sub_resource type="AnimationLibrary" id="AnimationLibrary_main"]',
        "_data = {",
        ",\n".join(lib),
        "}",
        "",
        f'[node name="{root}" type="CharacterBody2D"]',
        "",
        '[node name="AnimatedSprite2D" type="AnimatedSprite2D" parent="."]',
        "texture_filter = 1",
        'sprite_frames = ExtResource("1_frames")',
    ]
    if default_anim is not None:
        lines.append(f'animation = &"{_gd_str(default_anim)}"')
    lines += [
        "centered = false",
        f"offset = {_vec(-px, -py)}",
        "",
        '[node name="CollisionShape2D" type="CollisionShape2D" parent="."]',
        f"position = {_vec(hurt['x'] + hurt['w'] / 2 - px, hurt['y'] + hurt['h'] / 2 - py)}",
        'shape = SubResource("RectangleShape2D_body")',
        "",
        '[node name="Hitbox" type="Area2D" parent="."]',
        "",
        '[node name="CollisionShape2D" type="CollisionShape2D" parent="Hitbox"]',
        f"position = {_vec(hit['x'] + hit['w'] / 2 - px, hit['y'] + hit['h'] / 2 - py)}",
        'shape = SubResource("RectangleShape2D_hitbox")',
        "disabled = true",
        "",
        '[node name="AnimationPlayer" type="AnimationPlayer" parent="."]',
        "libraries = {",
        '"": SubResource("AnimationLibrary_main")',
        "}",
        "",
    ]
    return "\n".join(lines)


def export_godot_scene(
    frames: dict[str, Image.Image],
    out_dir: str,
    name: str,
    spriteframes_res_path: str,
    animations: dict,
    master: Image.Image | None = None,
    parts_path: str | None = None,
    parts_legend: dict | None = None,
    facing: str | None = None,
    fps: int = 8,
) -> dict:
    """Compute boxes for `frames` and write `<out_dir>/<name>.tscn` (see `build_godot_scene`).

    Returns `{"tscn", "pivot", "hitbox_frames", "boxes"}`.
    """
    name = _validate_name(name)
    _validate_res_path(spriteframes_res_path)
    boxes = compute_frame_boxes(
        frames,
        master=master,
        parts_path=parts_path,
        parts_legend=parts_legend,
        animations=animations,
        facing=facing,
    )
    text = build_godot_scene(name, spriteframes_res_path, boxes, animations, fps=fps)
    os.makedirs(out_dir, exist_ok=True)
    tscn = os.path.join(out_dir, f"{name}.tscn")
    _fsio.write_text(tscn, text)
    return {"tscn": tscn, "pivot": boxes["pivot"], "hitbox_frames": boxes["hitbox_frames"], "boxes": boxes}
