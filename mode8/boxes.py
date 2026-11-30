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
from .godot_paths import check_ref, godot_ref

HITBOX_ANIM_PREFIXES = ("attack", "fire", "cast", "flare", "slash", "strike")

#: `build_godot_scene(kind=...)`: `character` = CharacterBody2D actor, `static` = StaticBody2D prop,
#: `sprite` = plain Node2D decoration (no physics), `auto` = character when the animations look like an
#: actor's (:data:`ACTOR_ANIMATIONS`), else sprite.
SCENE_KINDS = ("auto", "character", "static", "sprite")
ACTOR_ANIMATIONS = frozenset({
    "idle", "walk", "run", "jump", "fall", "attack", "hurt", "hit", "death", "die", "dash", "climb", "crouch",
    "cast", "fire", "shoot", "slash", "strike", "block", "roll", "land", "knockback", "fly", "swim",
})
ACTOR_SCRIPT_NAME = "mode8_actor.gd"

ACTOR_SCRIPT = """extends CharacterBody2D
## Mode 8 actor script, written next to every scene `mode8 export --formats godot_scene` makes and
## shared by them. It is rewritten on each export: extend it instead of editing it
##     extends "res://path/to/mode8_actor.gd"
## or detach it from the scene root and use your own controller.
##
## * Plays `idle_animation` on start. play_animation(name) plays any animation; a one-shot animation
##   (loop off) emits `animation_done` when it ends and returns to idle.
## * `facing` (1 = right, -1 = left), or face(direction), mirrors the sprite with flip_h around the
##   feet pivot and mirrors the body shape and the hitbox with it.
## * Animations with a hitbox (attack, fire, ...) run through the AnimationPlayer, which switches the
##   Hitbox on exactly on their active frames.
## * `gravity` in px/s^2 (0 = off, e.g. 980 for a platformer) is applied with move_and_slide().

signal animation_done(anim: StringName)

@export var idle_animation: StringName = &"idle"
@export var gravity: float = 0.0
## Set when the art itself faces left (Mode 8 sprites face right unless drawn with facing=left).
@export var art_faces_left: bool = false
@export var facing: int = 1:
	set(value):
		facing = -1 if value < 0 else 1
		if is_node_ready():
			_apply_facing()

@onready var sprite: AnimatedSprite2D = $AnimatedSprite2D
@onready var anim_player: AnimationPlayer = get_node_or_null("AnimationPlayer")
@onready var emission: AnimatedSprite2D = get_node_or_null("AnimatedSprite2D/Emission")

var _pivot_x := 0.0
var _base_x := {}


func _ready() -> void:
	_pivot_x = -sprite.offset.x
	for path in ["CollisionShape2D", "Hitbox/CollisionShape2D"]:
		var node := get_node_or_null(path) as Node2D
		if node:
			_base_x[node] = node.position.x
	sprite.animation_finished.connect(_on_sprite_finished)
	sprite.frame_changed.connect(_sync_emission)
	sprite.animation_changed.connect(_sync_emission)
	if anim_player:
		anim_player.animation_finished.connect(_on_player_finished)
	if emission:
		emission.stop()
	_apply_facing()
	if not sprite.is_playing():
		play_animation(idle_animation)


## Turn towards `direction` (negative = left, positive = right, 0 keeps the current facing).
func face(direction: float) -> void:
	if direction != 0.0:
		facing = -1 if direction < 0.0 else 1


func play_animation(anim: StringName) -> void:
	if anim_player and anim_player.has_animation(anim):
		sprite.stop()
		anim_player.play(anim)
	elif sprite.sprite_frames and sprite.sprite_frames.has_animation(anim):
		if anim_player and anim_player.is_playing():
			anim_player.stop()
		sprite.play(anim)


func _physics_process(delta: float) -> void:
	if gravity != 0.0:
		if not is_on_floor():
			velocity.y += gravity * delta
		move_and_slide()


func _frame_width() -> float:
	if sprite.sprite_frames == null or not sprite.sprite_frames.has_animation(sprite.animation):
		return 0.0
	var tex := sprite.sprite_frames.get_frame_texture(sprite.animation, sprite.frame)
	return float(tex.get_width()) if tex else 0.0


func _apply_facing() -> void:
	var mirrored := (facing < 0) != art_faces_left
	sprite.flip_h = mirrored
	sprite.offset.x = (_pivot_x - _frame_width()) if mirrored else -_pivot_x
	for node in _base_x:
		node.position.x = -_base_x[node] if mirrored else _base_x[node]
	_sync_emission()


func _sync_emission() -> void:
	if emission == null:
		return
	if emission.animation != sprite.animation:
		emission.animation = sprite.animation
	emission.frame = sprite.frame
	emission.flip_h = sprite.flip_h
	emission.offset = sprite.offset


func _on_sprite_finished() -> void:
	var anim := sprite.animation
	if anim != idle_animation and not sprite.sprite_frames.get_animation_loop(anim):
		animation_done.emit(anim)
		play_animation(idle_animation)


func _on_player_finished(anim: StringName) -> void:
	if anim == &"RESET":
		return
	animation_done.emit(anim)
	play_animation(idle_animation)
"""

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

def pivot_reference(frames: dict[str, Image.Image] | None, master: Image.Image | None = None) -> Image.Image:
    """The image the shared feet pivot (and the body shape) is measured on.

    The frames are what the engine draws, so the ``idle`` frame (or ``<prefix>_idle``) wins; then
    `master`; then the first frame. Measuring the master when frames exist put the feet 1 px into
    the floor whenever the frames differ from it at the feet, e.g. ``mode8 anim`` re-inks a 1 px
    outline ring on a master that had none (its frames are 1 px taller than the master at the feet).
    """
    frames = frames or {}
    for fname, im in frames.items():
        low = fname.lower()
        if im is not None and (low == "idle" or low.endswith("_idle") or low.endswith("-idle")):
            return im.convert("RGBA")
    if master is not None:
        return master.convert("RGBA")
    if not frames:
        raise InputError("a pivot needs at least one frame or a master", param="frames")
    return next(iter(frames.values())).convert("RGBA")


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
        raise InputError(f"facing must be 'left' or 'right', got {facing!r}", param="facing")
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


def _runs(row: np.ndarray) -> list[tuple[int, int]]:
    """Opaque runs `[(x0, x1), ...]` (x1 exclusive) of one boolean row."""
    cols = np.flatnonzero(row)
    if not cols.size:
        return []
    out: list[tuple[int, int]] = []
    start = prev = int(cols[0])
    for c in cols[1:]:
        c = int(c)
        if c != prev + 1:
            out.append((start, prev + 1))
            start = c
        prev = c
    out.append((start, prev + 1))
    return out


def torso_column(im: Image.Image) -> tuple[int, int] | None:
    """The `(x0, x1)` column range (x1 exclusive) of the sprite's torso, or None when it is empty.

    Measured on the middle band of the figure (30% to 70% of its height): in each row the opaque run
    under the figure's center column (the median opaque column of that band) is taken, and the median
    of their left and right edges is the torso. An arm, a held weapon or a cape that widens only some
    rows does not move it; legs spread wide below the band do not widen it.
    """
    opaque = _opaque(im)
    bb = _mask_bbox(opaque)
    if bb is None:
        return None
    x0, y0, x1, y1 = bb
    h = y1 - y0
    band = range(y0 + int(h * 0.30), max(y0 + int(h * 0.30) + 1, y0 + int(round(h * 0.70))))
    xs = np.nonzero(opaque[band.start:band.stop])[1]
    cx = float(np.median(xs)) if xs.size else (x0 + x1) / 2.0
    lefts, rights = [], []
    for y in band:
        runs = _runs(opaque[y])
        if not runs:
            continue
        r = min(runs, key=lambda r: (0.0 if r[0] <= cx < r[1] else min(abs(cx - r[0]), abs(cx - r[1] + 1)), r[0]))
        lefts.append(r[0])
        rights.append(r[1])
    if not lefts:
        return None
    lo, hi = int(round(float(np.median(lefts)))), int(round(float(np.median(rights))))
    return (lo, hi) if hi > lo else (lo, lo + 1)


def body_from_image(im: Image.Image, foot_rows: int = 2) -> dict | None:
    """Physics body box `{"x", "y", "w", "h"}` for a `CharacterBody2D`, fitted to the feet, or None.

    Horizontally it is the torso column (:func:`torso_column`) kept within the span of the feet: the
    opaque columns of the bottom `foot_rows` rows, grouped with gaps up to 1/8 of the sprite width,
    keeping the groups near the torso (a cape or tail that touches the ground farther out is left out).
    A wide stance therefore gets a body under the torso, centred, never one foot; a figure standing on
    narrow feet gets its feet. The result is inset by the 1 px outline when at least 6 px wide.
    Vertically it runs from the top of the sprite (inset by the outline) down to one past the lowest
    opaque row (the feet pivot), so the shape's bottom edge is the node origin and the body stands on
    the floor.
    """
    opaque = _opaque(im)
    bb = _mask_bbox(opaque)
    if bb is None:
        return None
    x0, y0, x1, y1 = bb
    band = opaque[max(y0, y1 - max(1, int(foot_rows))):y1].any(axis=0)
    gap = max(2, (x1 - x0) // 8)
    groups: list[tuple[int, int]] = []
    for r in _runs(band):
        if groups and r[0] - groups[-1][1] <= gap:
            groups[-1] = (groups[-1][0], r[1])
        else:
            groups.append(r)
    torso = torso_column(im) or (x0, x1)
    tw = torso[1] - torso[0]
    near = [g for g in groups if g[1] > torso[0] - tw / 2 and g[0] < torso[1] + tw / 2]
    if not near:
        cx = (torso[0] + torso[1]) / 2.0
        near = [min(groups, key=lambda g: min(abs(cx - g[0]), abs(cx - g[1])))]
    feet = (min(g[0] for g in near), max(g[1] for g in near))
    fx0, fx1 = max(torso[0], feet[0]), min(torso[1], feet[1])
    if fx1 - fx0 < 3:  # the torso hangs past the feet (a lunge): stand on the feet
        fx0, fx1 = feet
    if fx1 - fx0 >= 6:
        fx0, fx1 = fx0 + 1, fx1 - 1
    top = y0 + 1 if y1 - y0 >= 6 else y0
    return _box(fx0, top, fx1, y1)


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
    """Anticipation and follow-through frames (``windup``, ``recover``) never carry a hitbox."""
    low = name.lower()
    return "windup" in low or "recover" in low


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

    The feet pivot, body shape and bounds are measured on :func:`pivot_reference` (the `idle`
    frame, else `master`, else the first frame) and shared by every frame; a parts map aligns with
    `master` (else the `idle` frame, else the first frame). `parts_path` (a part-label PNG the size of the reference, with its
    legend from `parts_legend` or the `<parts>.json` beside it) refines the boxes to the body and
    weapon parts. Hitboxes exist only on active frames: frames of animations whose name starts
    with one of `hitbox_anims` and frames named that way, never `windup` frames. Returns
    `{"pivot", "frame_size", "body", "bounds", "collision_polygon", "hitbox_frames",
    "frames": {name: {"hurtbox", "hitbox"}}}`: `body` is :func:`body_from_image` of the reference
    (the `CharacterBody2D` shape) and `bounds` its opaque bounding box (a static prop's shape).
    """
    if not frames and master is None:
        raise InputError("compute_frame_boxes needs at least one frame or a master", param="frames")
    if facing not in (None, "left", "right"):
        raise InputError(f"facing must be 'left' or 'right', got {facing!r}", param="facing")
    ref = master
    if ref is None:
        ref = frames["idle"] if frames.get("idle") is not None else next(iter(frames.values()))
    ref = ref.convert("RGBA")  # the parts map is painted on this one
    feet = pivot_reference(frames, master)  # what the engine draws: pivot, body and bounds
    pivot = pivot_from_master(feet)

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
        "frame_size": [int(feet.width), int(feet.height)],
        "body": body_from_image(feet),
        "bounds": _box(*(_mask_bbox(_opaque(feet)) or (0, 0, feet.width, feet.height))),
        "collision_polygon": collision_polygon(feet),
        "hitbox_frames": active,
        "frames": per_frame,
    }


BOX_OVERRIDES_SCHEMA = "mode8.boxes/1"


def apply_box_overrides(computed: dict, overrides: dict | None) -> dict:
    """`computed` (:func:`compute_frame_boxes` output) with hand-edited boxes applied, as Studio
    stores them in ``assets/<name>/boxes.json``::

        {"schema": "mode8.boxes/1", "body"?: box | null,
         "frames": {frame: {"hurtbox"?: box | null, "hitbox"?: box | null}}}

    A missing key keeps the computed box, ``null`` removes it, a box ``{"x", "y", "w", "h"}`` (whole
    numbers, w and h at least 1, inside the frame) replaces it. ``hitbox_frames`` becomes the frames
    whose effective hitbox is set, in frame order. Unknown frames are an :class:`InputError`. The input
    is not modified.
    """
    import copy

    out = copy.deepcopy(computed)
    if not overrides:
        return out
    if not isinstance(overrides, dict):
        raise InputError("box overrides must be a JSON object", param="box_overrides")
    schema = overrides.get("schema", BOX_OVERRIDES_SCHEMA)
    if schema != BOX_OVERRIDES_SCHEMA:
        raise InputError(f"box overrides schema must be {BOX_OVERRIDES_SCHEMA!r}, got {schema!r}", param="box_overrides")
    fw, fh = (int(v) for v in out.get("frame_size") or (0, 0))

    def check(box, where):
        if box is None:
            return None
        if not isinstance(box, dict) or set(box) - {"x", "y", "w", "h"} or len(box) != 4 or not all(
                isinstance(box[k], int) and not isinstance(box[k], bool) for k in box):
            raise InputError(f"{where} must be null or {{x, y, w, h}} whole numbers", param="box_overrides")
        if box["w"] < 1 or box["h"] < 1 or box["x"] < 0 or box["y"] < 0 or (
                fw and box["x"] + box["w"] > fw) or (fh and box["y"] + box["h"] > fh):
            raise InputError(f"{where} {box} is not inside the {fw}x{fh} frame", param="box_overrides")
        return dict(box)

    if "body" in overrides:
        out["body"] = check(overrides["body"], "body")
    frames = overrides.get("frames") or {}
    if not isinstance(frames, dict):
        raise InputError("box overrides 'frames' must be an object of frame -> boxes", param="box_overrides")
    unknown = sorted(set(frames) - set(out.get("frames") or {}))
    if unknown:
        raise InputError(f"box overrides name unknown frame(s): {', '.join(unknown)}", param="box_overrides")
    for fname, spec in frames.items():
        if not isinstance(spec, dict) or set(spec) - {"hurtbox", "hitbox"}:
            raise InputError(f"box overrides for {fname!r} take only hurtbox / hitbox", param="box_overrides")
        for kind in ("hurtbox", "hitbox"):
            if kind in spec:
                out["frames"][fname][kind] = check(spec[kind], f"{fname}.{kind}")
    out["hitbox_frames"] = [f for f in out["frames"] if (out["frames"][f] or {}).get("hitbox")]
    return out


def load_box_overrides(path: str | os.PathLike) -> dict | None:
    """Read a ``boxes.json`` overrides file (None when it does not exist)."""
    import json

    path = os.fspath(path)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as exc:
        raise InputError(f"cannot read box overrides {path}: {exc}", param="box_overrides", path=path) from None
    return doc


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
        raise InputError("scene name must be a non-empty string", param="name")
    if len(name) > 128:
        raise InputError("scene name must be at most 128 characters", param="name")
    if _CONTROL_RE.search(name):
        raise InputError("scene name must not contain newlines or control characters", param="name")
    if "/" in name or "\\" in name or name in (".", "..") or name.startswith("."):
        raise InputError(f"scene name {name!r} must not contain path separators or start with '.'", param="name")
    return name


def _validate_res_path(path, param: str = "spriteframes_res_path") -> str:
    """A path for an ``ext_resource`` line: ``res://...`` or relative to the scene
    (:func:`mode8.godot_paths.check_ref`)."""
    return check_ref(path, param=param)


def resolve_scene_kind(kind: str, animations: dict | None, frame_names: list[str]) -> str:
    """Resolve ``kind="auto"``: `character` when an animation (or frame) name, minus a ``<prefix>_``,
    is an actor animation (:data:`ACTOR_ANIMATIONS`), else `sprite`."""
    if kind not in SCENE_KINDS:
        raise InputError(f"scene kind must be one of {', '.join(SCENE_KINDS)}, got {kind!r}", param="kind")
    if kind != "auto":
        return kind
    names = list(animations or {}) + list(frame_names)
    for n in names:
        parts = re.split(r"[_\-]", str(n).lower())
        if any(p in ACTOR_ANIMATIONS for p in parts):
            return "character"
    return "sprite"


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
        dur = anim.get("durations") if isinstance(anim, dict) else None
        ticks = [int(t) for t in dur] if isinstance(dur, (list, tuple)) and len(dur) == len(seq) else [1] * len(seq)
        out[str(aname)] = {"frames": seq, "fps": max(1, int(a_fps or fps)), "loop": bool(loop), "ticks": ticks}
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


def build_godot_scene(
    name: str,
    spriteframes_res_path: str,
    boxes: dict,
    animations: dict,
    fps: int = 8,
    *,
    kind: str = "auto",
    actor_script_res_path: str | None = None,
    emission_material_res_path: str | None = None,
) -> str:
    """Return the text of a playable Godot 4 `.tscn` for a sprite set.

    `kind` (:data:`SCENE_KINDS`) picks the root. A `character` root is a `CharacterBody2D` holding:

      * `AnimatedSprite2D` using the `SpriteFrames` at `spriteframes_res_path`, pixel-crisp
        (`texture_filter = 1`), `centered = false`, offset by `-pivot` so the feet sit on the origin,
        autoplaying `idle` (else the first animation), so an instance animates with no code;
      * `CollisionShape2D`: a `RectangleShape2D` fitted to the feet (`boxes["body"]`, see
        :func:`body_from_image`) whose bottom edge is the node origin;
      * `Hitbox` (`Area2D`) with a `CollisionShape2D` covering the active hitbox frames, disabled
        by default;
      * `AnimationPlayer` with a `RESET` animation plus one animation per hitbox-bearing animation
        (e.g. `attack`, `fire`) that plays the sprite frames and keys
        `Hitbox/CollisionShape2D:disabled` to `false` on active frames and `true` on windup/end;
      * with `actor_script_res_path`, the shared actor script (:data:`ACTOR_SCRIPT`) on the root.

    A `static` root is a `StaticBody2D` (a solid prop: crate, chest) whose shape is the opaque bounds
    (`boxes["bounds"]`); a `sprite` root is a plain `Node2D` (decoration: torch, banner). Both hold the
    same autoplaying `AnimatedSprite2D` (a single-frame export simply shows its frame) and no hitbox. `emission_material_res_path` adds an `Emission`
    child of the sprite (same frames, the additive emission material) that the actor script keeps in
    sync. Paths may be relative to the scene or `res://` (:func:`mode8.godot_paths.check_ref`).

    `boxes` is `compute_frame_boxes` output; `animations` is `{name: {"frames", "fps", "loop"}}`
    (inferred from frame names when empty). Shapes are pivot-relative.
    """
    name = _validate_name(name)
    res_path = _validate_res_path(spriteframes_res_path)
    if actor_script_res_path is not None:
        _validate_res_path(actor_script_res_path, "actor_script_res_path")
    if emission_material_res_path is not None:
        _validate_res_path(emission_material_res_path, "emission_material_res_path")
    fps = max(1, int(fps))
    frame_boxes = boxes.get("frames") or {}
    frame_names = list(frame_boxes)
    px, py = (int(v) for v in boxes.get("pivot") or [0, 0])
    anims = _normalize_scene_anims(animations, frame_names, fps)
    kind = resolve_scene_kind(kind, anims, frame_names)
    character = kind == "character"
    active = set(boxes.get("hitbox_frames") or []) if character else set()
    fw, fh = boxes.get("frame_size") or [1, 1]

    idle = frame_boxes.get("idle") or {}
    hurt = idle.get("hurtbox")
    if hurt is None:
        hurt = next((fb.get("hurtbox") for fb in frame_boxes.values() if fb.get("hurtbox")), None)
    if hurt is None:
        hurt = {"x": 0, "y": 0, "w": max(1, int(fw)), "h": max(1, int(fh))}
    hit = _union([(frame_boxes.get(f) or {}).get("hitbox") for f in frame_names if f in active])
    if hit is None:
        hit = dict(hurt)
    if character:
        body = boxes.get("body")
        if not body:  # older box dicts: the hurtbox extended down to the feet line
            body = dict(hurt)
            if py > body["y"] + body["h"]:
                body["h"] = py - body["y"]
    else:
        body = boxes.get("bounds") or {"x": 0, "y": 0, "w": max(1, int(fw)), "h": max(1, int(fh))}

    hit_anims = [a for a, spec in anims.items() if any(f in active for f in spec["frames"])]
    default_anim = "idle" if "idle" in anims else next((a for a in anims if a.endswith("_idle")), None)
    if default_anim is None:
        default_anim = next(iter(anims), None)

    anim_ids: dict[str, str] = {}
    used: set[str] = {"Animation_RESET"}
    for a in hit_anims:
        base = f"Animation_{_gd_id(a)}"
        sid, k = base, 2
        while sid in used:
            sid, k = f"{base}_{k}", k + 1
        used.add(sid)
        anim_ids[a] = sid

    ext = [("SpriteFrames", res_path, "1_frames")]
    script = actor_script_res_path if character else None
    if script is not None:
        ext.append(("Script", script, "2_actor"))
    if emission_material_res_path is not None:
        ext.append(("ShaderMaterial", emission_material_res_path, "3_emission"))
    # body + hitbox shapes, RESET, one per hit animation, the library; a static prop only has its shape.
    subs = (4 + len(hit_anims)) if character else (1 if kind == "static" else 0)
    root = _gd_id(name) or "Sprite"
    lines = [f"[gd_scene load_steps={len(ext) + subs + 1} format=3]", ""]
    lines += [f'[ext_resource type="{t}" path="{_gd_str(p)}" id="{i}"]' for t, p, i in ext]
    lines.append("")
    if kind in ("character", "static"):
        lines += [
            '[sub_resource type="RectangleShape2D" id="RectangleShape2D_body"]',
            f"size = {_vec(body['w'], body['h'])}",
            "",
        ]
    if character:
        lines += [
            '[sub_resource type="RectangleShape2D" id="RectangleShape2D_hitbox"]',
            f"size = {_vec(hit['w'], hit['h'])}",
            "",
            '[sub_resource type="Animation" id="Animation_RESET"]',
            'resource_name = "RESET"',
            "length = 0.001",
        ]
        lines += _value_track(0, "Hitbox/CollisionShape2D:disabled", [0], ["true"])
        if default_anim is not None:
            lines += _value_track(1, "AnimatedSprite2D:animation", [0], [f'&"{_gd_str(default_anim)}"'])
            lines += _value_track(2, "AnimatedSprite2D:frame", [0], ["0"])
        lines.append("")

        for a in hit_anims:
            spec = anims[a]
            seq, a_fps = spec["frames"], spec["fps"]
            step = 1.0 / a_fps
            starts, t = [], 0
            for ticks in spec.get("ticks") or [1] * len(seq):  # per-frame holds (animations[*].durations)
                starts.append(t * step)
                t += ticks
            length = t * step
            times = starts + [length]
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
        ]
    root_type = {"character": "CharacterBody2D", "static": "StaticBody2D", "sprite": "Node2D"}[kind]
    lines += [f'[node name="{root}" type="{root_type}"]']
    if script is not None:
        lines.append('script = ExtResource("2_actor")')
    lines += ["", '[node name="AnimatedSprite2D" type="AnimatedSprite2D" parent="."]']
    sprite_props = ["texture_filter = 1", 'sprite_frames = ExtResource("1_frames")']
    if default_anim is not None:
        sprite_props += [f'animation = &"{_gd_str(default_anim)}"', f'autoplay = "{_gd_str(default_anim)}"']
    sprite_props += ["centered = false", f"offset = {_vec(-px, -py)}"]
    lines += sprite_props + [""]
    if emission_material_res_path is not None:
        lines += ['[node name="Emission" type="AnimatedSprite2D" parent="AnimatedSprite2D"]',
                  'material = ExtResource("3_emission")'] + sprite_props + [""]
    if kind in ("character", "static"):
        lines += [
            '[node name="CollisionShape2D" type="CollisionShape2D" parent="."]',
            f"position = {_vec(body['x'] + body['w'] / 2 - px, body['y'] + body['h'] / 2 - py)}",
            'shape = SubResource("RectangleShape2D_body")',
            "",
        ]
    if character:
        lines += [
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
    *,
    kind: str = "auto",
    actor_script: bool = True,
    godot_res_prefix: str | None = None,
    emission_material_res_path: str | None = None,
    box_overrides: dict | None = None,
) -> dict:
    """Compute boxes for `frames` and write `<out_dir>/<name>.tscn` (see `build_godot_scene`).

    `box_overrides` (a ``boxes.json`` document, :func:`apply_box_overrides`) replaces computed boxes.

    For a `character` scene with `actor_script`, also writes the shared `mode8_actor.gd`
    (:data:`ACTOR_SCRIPT`) next to it, referenced relative to the scene unless `godot_res_prefix`
    is a ``res://`` folder. Returns `{"tscn", "kind", "pivot", "body", "hitbox_frames", "boxes",
    "actor_script", "files"}`.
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
    boxes = apply_box_overrides(boxes, box_overrides)
    resolved = resolve_scene_kind(kind, _normalize_scene_anims(animations, list(frames), max(1, int(fps))), list(frames))
    os.makedirs(out_dir, exist_ok=True)
    tscn = os.path.join(out_dir, f"{name}.tscn")
    files = [tscn]
    script_path = script_ref = None
    if resolved == "character" and actor_script:
        script_path = os.path.join(out_dir, ACTOR_SCRIPT_NAME)
        script_ref = godot_ref(script_path, referrer=tscn, prefix=godot_res_prefix, root=out_dir)
    text = build_godot_scene(name, spriteframes_res_path, boxes, animations, fps=fps, kind=resolved,
                             actor_script_res_path=script_ref,
                             emission_material_res_path=emission_material_res_path)
    if script_path is not None:
        _fsio.write_text(script_path, ACTOR_SCRIPT)
        files.append(script_path)
    _fsio.write_text(tscn, text)
    return {"tscn": tscn, "kind": resolved, "pivot": boxes["pivot"], "body": boxes.get("body"),
            "hitbox_frames": boxes["hitbox_frames"], "boxes": boxes, "actor_script": script_path, "files": files}
