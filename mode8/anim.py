"""mode8.anim: zero-boil sprite animation from ONE approved master sprite.

The built-in rigs pose the master with the skeleton of its blockout (:mod:`mode8.keyframes`): the
master is matched to the rig's blockouts, each opaque pixel is assigned to the limb, weapon, cape or
tail whose solid covers it, hidden areas are inpainted once, and every key moves those parts as
rigid pieces (whole-pixel moves for the head and torso, RotSprite rotations for limbs and weapons),
re-grounded on the master's foot line and re-inked with the master's outline. The blob rig squashes
and stretches the master about its base with the face held rigid. The vehicle rig and custom JSON rigs
move proportional bands of pixels.

Canonical frame names (the contract shared with `mode8.export` and the engine templates; the exact
lists and timing live in :data:`RIG_ANIMATIONS`):

    humanoid        idle idle_1..3, walk_0..walk_5, jump, windup attack recover, hurt
    quadruped       idle idle_1..3, run_0..run_5, jump, windup attack recover, hurt
    boss_quadruped  idle idle_1..3, charge_0..charge_5, windup attack recover, cast, hurt
    flyer           idle idle_1..3 (wing flap), flare, hurt
    topdown         idle idle_1..3, walk_0..walk_5, windup attack recover, hurt   (3/4 top-down, facing down)
    mech            idle idle_1..3, walk_0..walk_5, windup fire recover, hurt     (side view, facing right)
    vehicle         idle idle_1, thrust_0 thrust_1, bank_left bank_right            (top-down, facing up)
    blob            idle idle_1..3, walk_0..walk_5 (grounded), hop_0..hop_5 (airborne), windup attack recover, hurt

Custom rigs are plain JSON (see `validate_rig_spec`):

    {
      "name": "custom_biped",
      "canonical_facing": "right",
      "fps": 8,
      "parts": {
        "torso": {"box": [0.25, 0.0, 0.75, 0.65]},
        "leg_l": {"box": [0.25, 0.65, 0.50, 1.0], "pivot_y": 0.65},
        "leg_r": {"box": [0.50, 0.65, 0.75, 1.0], "pivot_y": 0.65}
      },
      "frames": {
        "idle":   {"ops": [{"part": "torso"}, {"part": "leg_l"}, {"part": "leg_r"}]},
        "walk_0": {"ops": [{"part": "leg_l", "shear_x": -0.3, "dx": -1},
                           {"part": "leg_r", "shear_x": 0.3, "dx": 1},
                           {"part": "torso"}]}
      }
    }

`box` is `[x0, y0, x1, y1]` (x1/y1 exclusive), either normalized 0.0..1.0 ratios of the master
size or pixel coordinates (auto-detected: every value <= 1.0 means ratios; set the rig-level
`"units": "px"` or `"ratio"` to force one). Each frame composites its ops in order (later ops
draw over earlier ones); an op copies one part with optional `dx` / `dy` pixel offsets and an
optional `shear_x` (horizontal pixels per row, measured from `pivot_y`), then the frame gets a
fresh 1px outer outline. An optional `"animations"` map (`{"walk": {"frames": [...], "fps": 8,
"loop": true}}`) overrides the grouping otherwise inferred from frame-name prefixes.
"""
from __future__ import annotations

import contextvars
import copy
import json
import os
import pathlib
import re

import numpy as np
from PIL import Image

from .errors import InputError
from .lint import add_outer_outline
from .pixelize import OUTLINE_DARK_L, OUTLINE_DARK_SHARE, outline_share, srgb_to_oklab

RIGS = ("humanoid", "quadruped", "boss_quadruped", "flyer", "topdown", "mech", "vehicle", "blob")

# Rigs animated by pose transfer from their blockout skeleton (:mod:`mode8.keyframes`).
KEYFRAME_RIGS = frozenset({"humanoid", "quadruped", "boss_quadruped", "flyer", "topdown", "mech", "blob"})

_IDLE4 = {"frames": ["idle", "idle_1", "idle_2", "idle_3"], "fps": 4, "loop": True, "durations": [2, 1, 2, 1]}
_ATTACK3 = {"frames": ["windup", "attack", "recover"], "fps": 8, "loop": False, "durations": [2, 1, 2]}


def _a(frames, fps, loop=True, durations=None) -> dict:
    out = {"frames": list(frames), "fps": fps, "loop": loop}
    if durations:
        out["durations"] = list(durations)
    return out


# Canonical frame grouping + timing per built-in rig. Frame order here is the canonical order.
# `durations` (optional) holds each frame's length in ticks of `fps` (an anticipation held longer
# than the strike); without it every frame lasts one tick.
RIG_ANIMATIONS: dict[str, dict[str, dict]] = {
    "humanoid": {
        "idle": dict(_IDLE4),
        "walk": _a([f"walk_{i}" for i in range(6)], 10),
        "jump": _a(["jump"], 8, False),
        "attack": dict(_ATTACK3),
        "hurt": _a(["hurt"], 8, False),
    },
    "quadruped": {
        "idle": dict(_IDLE4),
        "run": _a([f"run_{i}" for i in range(6)], 12),
        "jump": _a(["jump"], 8, False),
        "attack": dict(_ATTACK3),
        "hurt": _a(["hurt"], 8, False),
    },
    "boss_quadruped": {
        "idle": dict(_IDLE4),
        "charge": _a([f"charge_{i}" for i in range(6)], 10),
        "attack": dict(_ATTACK3),
        "cast": _a(["cast"], 6, False),
        "hurt": _a(["hurt"], 8, False),
    },
    "flyer": {
        "idle": _a(["idle", "idle_1", "idle_2", "idle_3"], 10),
        "flare": _a(["flare"], 6, False),
        "hurt": _a(["hurt"], 8, False),
    },
    "topdown": {
        "idle": dict(_IDLE4),
        "walk": _a([f"walk_{i}" for i in range(6)], 10),
        "attack": dict(_ATTACK3),
        "hurt": _a(["hurt"], 8, False),
    },
    "mech": {
        "idle": dict(_IDLE4),
        "walk": _a([f"walk_{i}" for i in range(6)], 8),
        "fire": _a(["windup", "fire", "recover"], 8, False, [2, 1, 2]),
        "hurt": _a(["hurt"], 8, False),
    },
    "vehicle": {
        "idle": _a(["idle", "idle_1"], 4),
        "thrust": _a(["thrust_0", "thrust_1"], 12),
        "bank": _a(["bank_left", "bank_right"], 8, False),
    },
    "blob": {
        "idle": dict(_IDLE4),
        "walk": _a([f"walk_{i}" for i in range(6)], 8),
        "hop": _a([f"hop_{i}" for i in range(6)], 10, False, [2, 1, 1, 2, 1, 2]),
        "attack": dict(_ATTACK3),
        "hurt": _a(["hurt"], 8, False),
    },
}

RIG_CANONICAL_FACING: dict[str, str | None] = {
    "humanoid": "right",
    "quadruped": "left",
    "boss_quadruped": "left",
    "flyer": None,
    "topdown": None,
    "mech": "right",
    "vehicle": None,
    "blob": "right",
}

# Animation names that play once instead of looping when grouping is inferred from frame names.
ONE_SHOT_ANIMATIONS = frozenset(
    {"jump", "fall", "land", "windup", "attack", "fire", "bank", "hurt", "hit", "cast", "flare", "death", "die",
     "open", "hop", "recover"}
)

# Rigs whose frames squash and stretch the whole silhouette on purpose (the blob): a bounding box that
# changes size between their frames is the animation, not jitter.
DEFORMING_RIGS = frozenset({"blob"})

# Animations whose poses intentionally lift the feet off the ground line (the built-in humanoid
# `jump` tucks and raises the legs, `hurt` is a knock-back hop, the blob's `hop` leaves the floor;
# custom rigs use the same names), so `mode8.verify.check_animation_stability` checks only their
# horizontal drift, never foot drift.
AIRBORNE_ANIMATIONS = frozenset({"jump", "fall", "hurt", "hit", "knockback", "hop"})

# Single-frame poses that belong to a neighbouring animation: (animation, ordered frame sequence).
# The frames merge when at least two of them are present and, when the animation shares its name
# with one of them, that one is present.
_SEQUENCE_MERGES = (
    ("attack", ("windup", "attack", "recover")),
    ("idle", ("idle", "breath")),
    ("idle", ("idle", "bob")),
    ("idle", ("idle", "hover")),
    ("fire", ("windup", "fire", "recover")),
    ("bank", ("bank_left", "bank_right")),
)

_FRAME_INDEX_RE = re.compile(r"^(.*?)[_\-]?(\d+)$")


def get_rig_metadata(rig: str) -> dict:
    """Return canonical frame names + animation grouping/timing for a built-in rig."""
    if rig not in RIGS:
        raise InputError(f"unknown rig '{rig}'; choose from {', '.join(RIGS)}", param="rig")
    animations = copy.deepcopy(RIG_ANIMATIONS[rig])
    frames = [f for a in animations.values() for f in a["frames"]]
    return {
        "rig": rig,
        "canonical_facing": RIG_CANONICAL_FACING[rig],
        "frames": frames,
        "animations": animations,
    }


def infer_animations(frame_names, fps: int = 8) -> dict[str, dict]:
    """Group frame names into animations by prefix (`walk_0..3` -> `walk`, `jump` -> `jump`).

    Numbered frames are ordered by their index (`idle`, `idle_1`, ... form one `idle`); `idle` plays at
    half speed; known one-shot poses (jump, attack, hurt, hop, ...) do not loop; `windup` + `attack` +
    `recover` merge into one `attack` sequence (`windup` + `fire` + `recover` into `fire` when there is
    no `attack`), `bank_left` + `bank_right` merge into `bank`, and the Mode 8 1.0 idle frames
    `breath` / `bob` / `hover` join `idle`, matching the built-in rig metadata.
    """
    groups: dict[str, list[tuple[int, str]]] = {}
    for name in frame_names:
        m = _FRAME_INDEX_RE.match(name)
        if m:
            key, idx = (m.group(1) or "default"), int(m.group(2))
        else:
            key, idx = name, 0
        groups.setdefault(key, []).append((idx, name))
    seqs = {key: [n for _, n in sorted(items, key=lambda t: t[0])] for key, items in groups.items()}

    for target, seq in _SEQUENCE_MERGES:
        present = [part for part in seq if seqs.get(part) == [part]]
        if len(present) < 2 or (target in seq and target not in present):
            continue
        keys = list(seqs)
        first = min(keys.index(part) for part in present)
        pos = sum(1 for k in keys[:first] if k not in present)
        items = [(k, v) for k, v in seqs.items() if k not in present]
        items.insert(pos, (target, list(present)))
        seqs = dict(items)

    fps = max(1, int(fps))
    out: dict[str, dict] = {}
    for key, names in seqs.items():
        out[key] = {
            "frames": names,
            "fps": max(1, fps // 2) if key == "idle" else fps,
            "loop": key not in ONE_SHOT_ANIMATIONS,
        }
    return out


# The outline every frame is re-inked with. #000000 unless the master carries its own dark outline in another
# color (generated art: `mode8 gen` keeps the model's line or adds one in the art's darkest color, BC7); then
# that line is lifted like a black one and each frame is re-inked in its color, so a frame never gets a
# second, black ring outside the art's own outline.
_BLACK = (0, 0, 0)
_INK: contextvars.ContextVar[tuple[int, int, int]] = contextvars.ContextVar("mode8_anim_ink", default=_BLACK)


def own_outline_color(master: Image.Image) -> tuple[int, int, int] | None:
    """The master's own outline color, or None when it has no dark outline or a #000000 one.

    A master is outlined when at least 60% of its silhouette boundary is dark (the rule `mode8 gen` uses
    to decide whether to add an outline); its color is the most common dark boundary color.
    """
    arr = np.asarray(master.convert("RGBA"))
    opaque = arr[..., 3] >= 128
    if not opaque.any() or outline_share(arr) < OUTLINE_DARK_SHARE:
        return None
    pad = np.pad(~opaque, 1, constant_values=True)
    edge = opaque & (pad[:-2, 1:-1] | pad[2:, 1:-1] | pad[1:-1, :-2] | pad[1:-1, 2:])
    rgb = arr[..., :3][edge]
    dark = rgb[srgb_to_oklab(rgb.astype(float))[:, 0] <= OUTLINE_DARK_L]
    colors, counts = np.unique(dark, axis=0, return_counts=True)
    color = tuple(int(v) for v in colors[int(np.argmax(counts))])
    return None if color == _BLACK else color


def _ink(frame: Image.Image) -> Image.Image:
    """Re-ink a posed frame with the 1px outer outline, in the color the master's outline had."""
    return add_outer_outline(frame, _INK.get())


def _strip_outline(im: Image.Image) -> Image.Image:
    """Remove only the OUTER outline, keeping interior dark pixels (eyes, slits).

    A pure-black pixel is stripped only when it sits on the sprite boundary: on the image edge or
    4-connected to a transparent (alpha < 128) pixel of the original image. When the master has its
    own outline in another dark color (see :func:`own_outline_color`), boundary pixels of that color
    are lifted the same way. Semi-transparent pixels are cleared so the result has binary alpha.
    """
    im = im.convert("RGBA").copy()
    w, h = im.size
    px = im.load()
    ink = _INK.get()
    solid = [[px[x, y][3] >= 128 for x in range(w)] for y in range(h)]
    strip: list[tuple[int, int]] = []
    for y in range(h):
        for x in range(w):
            if not solid[y][x]:
                strip.append((x, y))
            elif px[x, y][:3] == _BLACK or px[x, y][:3] == ink:
                on_edge = x == 0 or y == 0 or x == w - 1 or y == h - 1
                if on_edge or not (solid[y][x - 1] and solid[y][x + 1] and solid[y - 1][x] and solid[y + 1][x]):
                    strip.append((x, y))
    for x, y in strip:
        px[x, y] = (0, 0, 0, 0)
    return im


def _part_seam_info(
    part_id_map: np.ndarray,
) -> tuple[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray], set[tuple[int, int]]]:
    """Extract 4-connected inter-part master seam edges and directed vertical part adjacencies.

    Returns ``((ay_src, ax_src, by_src, bx_src), vert_adj)`` where every edge connects two
    4-adjacent opaque master pixels belonging to different nonzero parts, and ``vert_adj`` holds
    every ``(p_top, p_bot)`` pair where ``p_top`` sits directly above ``p_bot`` in the master.
    """
    vmask = (part_id_map[:-1, :] > 0) & (part_id_map[1:, :] > 0) & (part_id_map[:-1, :] != part_id_map[1:, :])
    vy, vx = np.nonzero(vmask)
    hmask = (part_id_map[:, :-1] > 0) & (part_id_map[:, 1:] > 0) & (part_id_map[:, :-1] != part_id_map[:, 1:])
    hy, hx = np.nonzero(hmask)
    ay_src = np.concatenate([vy, hy])
    ax_src = np.concatenate([vx, hx])
    by_src = np.concatenate([vy + 1, hy])
    bx_src = np.concatenate([vx, hx + 1])
    if len(vy):
        pairs = np.unique(np.stack([part_id_map[vy, vx], part_id_map[vy + 1, vx]], axis=1), axis=0)
        vert_adj = {(int(pt), int(pb)) for pt, pb in pairs}
    else:
        vert_adj = set()
    return (ay_src, ax_src, by_src, bx_src), vert_adj


def _paint_part_pixels(
    core: np.ndarray,
    frame: np.ndarray,
    sel: np.ndarray,
    pivot: int,
    shear_x: float,
    dx: int,
    dy: int,
    *,
    pid: int = 0,
    order: int = 0,
    frame_pid: np.ndarray | None = None,
    frame_src_y: np.ndarray | None = None,
    frame_moved: np.ndarray | None = None,
    landed_x: np.ndarray | None = None,
    landed_y: np.ndarray | None = None,
    landed_order: np.ndarray | None = None,
) -> None:
    """Copy selected opaque core pixels into ``frame`` with per-row shear + offset (1px border kept free)."""
    h, w = sel.shape
    ys, xs = np.nonzero(sel)
    if not len(ys):
        return
    shift = np.round((ys - pivot) * shear_x).astype(int) + dx
    nx, ny = xs + shift, ys + dy
    ok = (nx >= 1) & (nx < w - 1) & (ny >= 1) & (ny < h - 1)
    if not ok.any():
        return
    sy, sx = ys[ok], xs[ok]
    dy_i, dx_i = ny[ok], nx[ok]
    frame[dy_i, dx_i] = core[sy, sx]
    if frame_pid is not None:
        frame_pid[dy_i, dx_i] = pid
    if frame_src_y is not None:
        frame_src_y[dy_i, dx_i] = sy
    if frame_moved is not None:
        frame_moved[dy_i, dx_i] = (dy_i != sy) | (dx_i != sx)
    if landed_x is not None and landed_y is not None and landed_order is not None:
        # Keep the first landing per source pixel so stretched multi-pass parts (e.g. vehicle thrust)
        # preserve their base attachment to neighboring parts.
        unseen = landed_order[sy, sx] < 0
        if unseen.any():
            usy, usx = sy[unseen], sx[unseen]
            landed_x[usy, usx] = dx_i[unseen]
            landed_y[usy, usx] = dy_i[unseen]
            landed_order[usy, usx] = order


def _seal_part_seams(
    core: np.ndarray,
    part_id_map: np.ndarray,
    frame: np.ndarray,
    frame_pid: np.ndarray,
    frame_src_y: np.ndarray,
    frame_moved: np.ndarray,
    seam_edges: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray],
    vert_adj: set[tuple[int, int]],
    landed_x: np.ndarray,
    landed_y: np.ndarray,
    landed_order: np.ndarray,
    max_gap: int = 2,
) -> None:
    """Close 1..max_gap px transparent joint cracks opened when adjacent parts move apart.

    Never overwrites opaque pixels, never fills pre-existing transparent pockets from the master,
    and never bridges non-adjacent limbs (like open air between ankles). Uses only master pixels
    from the bounding parts, so output stays palette-locked.
    """
    h, w = frame.shape[:2]
    ay_src, ax_src, by_src, bx_src = seam_edges
    if len(ay_src):
        oa = landed_order[ay_src, ax_src]
        ob = landed_order[by_src, bx_src]
        valid = (oa >= 0) & (ob >= 0)
        if valid.any():
            v_idx = np.nonzero(valid)[0]
            ax = landed_x[ay_src[v_idx], ax_src[v_idx]]
            ay = landed_y[ay_src[v_idx], ax_src[v_idx]]
            bx = landed_x[by_src[v_idx], bx_src[v_idx]]
            by = landed_y[by_src[v_idx], bx_src[v_idx]]
            dist = np.maximum(np.abs(bx - ax), np.abs(by - ay))
            torn = (dist >= 2) & (dist <= max_gap + 1)
            if torn.any():
                base_opaque = frame[..., 3] >= 128
                fill_prio = np.full((h, w), -1, dtype=np.int32)
                for pos in np.nonzero(torn)[0]:
                    i = int(v_idx[pos])
                    x0, y0 = int(ax[pos]), int(ay[pos])
                    x1, y1 = int(bx[pos]), int(by[pos])
                    p_a, p_b = int(oa[i]), int(ob[i])
                    ca = core[ay_src[i], ax_src[i]]
                    cb = core[by_src[i], bx_src[i]]
                    pid_a = int(part_id_map[ay_src[i], ax_src[i]])
                    pid_b = int(part_id_map[by_src[i], bx_src[i]])
                    sy_a = int(ay_src[i])
                    sy_b = int(by_src[i])
                    n = int(dist[pos])
                    prio = max(p_a, p_b)
                    for k in range(1, n):
                        if 2 * k < n:
                            use_a = True
                        elif 2 * k > n:
                            use_a = False
                        else:
                            use_a = p_a >= p_b
                        if use_a:
                            mx = x0 + int(round((x1 - x0) * (k / n)))
                            my = y0 + int(round((y1 - y0) * (k / n)))
                            col, pid, src_y = ca, pid_a, sy_a
                        else:
                            mx = x1 + int(round((x0 - x1) * ((n - k) / n)))
                            my = y1 + int(round((y0 - y1) * ((n - k) / n)))
                            col, pid, src_y = cb, pid_b, sy_b
                        if 1 <= mx < w - 1 and 1 <= my < h - 1 and not base_opaque[my, mx] and prio > fill_prio[my, mx]:
                            frame[my, mx] = col
                            frame_pid[my, mx] = pid
                            frame_src_y[my, mx] = src_y
                            frame_moved[my, mx] = True
                            fill_prio[my, mx] = prio

    # Pass 2: seal any residual 1..max_gap px vertical cracks where a shifted column aligns two
    # adjacent master rows (sy_bot == sy_top + 1) from vertically adjacent parts across a newly
    # opened vertical gap. Pre-existing pockets in the master have sy_bot > sy_top + 1 and stay open.
    if vert_adj:
        opaque = frame[..., 3] >= 128
        for x in range(1, w - 1):
            col_op = opaque[:, x]
            if not col_op.any():
                continue
            ys = np.flatnonzero(col_op)
            if len(ys) < 2:
                continue
            gaps = np.diff(ys) - 1
            for g_idx in np.flatnonzero((gaps >= 1) & (gaps <= max_gap)):
                y_top = int(ys[g_idx])
                y_bot = int(ys[g_idx + 1])
                if y_top < 1 or y_bot >= h - 1:
                    continue
                sy_top = int(frame_src_y[y_top, x])
                sy_bot = int(frame_src_y[y_bot, x])
                if sy_top < 0 or sy_bot != sy_top + 1:
                    continue
                pt = int(frame_pid[y_top, x])
                pb = int(frame_pid[y_bot, x])
                if (pt, pb) not in vert_adj:
                    continue
                for y in range(y_top + 1, y_bot):
                    if (y - y_top) <= (y_bot - y):
                        frame[y, x] = frame[y_top, x]
                        frame_pid[y, x] = pt
                        frame_src_y[y, x] = sy_top
                    else:
                        frame[y, x] = frame[y_bot, x]
                        frame_pid[y, x] = pb
                        frame_src_y[y, x] = sy_bot
                    frame_moved[y, x] = True

    # Pass 3: close 1px completely enclosed inter-part pinholes caused by diagonal shear at a joint
    # boundary (transparent pixel whose 4 neighbors are all opaque, belong to >=2 parts, and at
    # least one neighbor moved). Leaves intra-part holes and unmoved frames completely untouched.
    opaque = frame[..., 3] >= 128
    enclosed = (
        ~opaque[1:-1, 1:-1]
        & opaque[:-2, 1:-1]
        & opaque[2:, 1:-1]
        & opaque[1:-1, :-2]
        & opaque[1:-1, 2:]
    )
    for hy, hx in zip(*np.nonzero(enclosed)):
        y, x = int(hy) + 1, int(hx) + 1
        if not (frame_moved[y - 1, x] or frame_moved[y + 1, x] or frame_moved[y, x - 1] or frame_moved[y, x + 1]):
            continue
        nbr_pids = {
            int(frame_pid[y - 1, x]),
            int(frame_pid[y + 1, x]),
            int(frame_pid[y, x - 1]),
            int(frame_pid[y, x + 1]),
        } - {0}
        if len(nbr_pids) >= 2:
            frame[y, x] = frame[y - 1, x]
            frame_pid[y, x] = frame_pid[y - 1, x]


def _shear_region(
    src: Image.Image,
    dst: Image.Image,
    box: tuple[int, int, int, int],
    y_pivot: int,
    shear_x: float,
    dx: int = 0,
    dy: int = 0,
) -> None:
    x0, y0, x1, y1 = box
    w, h = dst.size
    sp, dp = src.load(), dst.load()
    for y in range(max(0, y0), min(src.height, y1)):
        sx = int(round((y - y_pivot) * shear_x)) + dx
        ny = y + dy
        if not (1 <= ny < h - 1):
            continue
        for x in range(max(0, x0), min(src.width, x1)):
            c = sp[x, y]
            if c[3] >= 128:
                nx = x + sx
                if 1 <= nx < w - 1:
                    dp[nx, ny] = c


def _extract_accent_colors(core: Image.Image) -> tuple[tuple[int, int, int, int], ...]:
    """Extract sorted dark->bright colors directly from the master sprite for seamless articulated limbs."""
    counts: dict[tuple[int, int, int], int] = {}
    px = core.load()
    w, h = core.size
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            if a >= 128 and (r, g, b) != (0, 0, 0):
                counts[(r, g, b)] = counts.get((r, g, b), 0) + 1
    cols = sorted(counts.keys(), key=lambda c: 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2])
    if not cols:
        cols = [(68, 12, 24), (200, 32, 16), (248, 184, 32), (252, 220, 196)]
    while len(cols) < 4:
        cols.append(cols[-1])
    return (
        (*cols[0], 255),
        (*cols[len(cols) // 3], 255),
        (*cols[(2 * len(cols)) // 3], 255),
        (*cols[-1], 255),
    )


# ---------------------------------------------------------------------------
# Proportional band rigs (topdown / mech / vehicle)
# ---------------------------------------------------------------------------
# Each rig tiles the WHOLE sprite with non-overlapping ratio boxes `[x0, y0, x1, y1]` (canonical
# facing), so the zero-offset `idle` composite reproduces the master exactly. Frame ops use the
# custom-rig op format (`part`, `shear_x`, `dx`, `dy`; shear pivots on `pivots[part]`, else the top
# of the band) and composite back-to-front. `mode8.parts` reuses these bands + ops verbatim for
# its painted-label version of the same rigs.

def _band_op(part: str, dx: int = 0, dy: int = 0, shear_x: float = 0.0) -> dict:
    return {"part": part, "shear_x": shear_x, "dx": dx, "dy": dy}


def _topdown_ops(ll=(0, 0), lr=(0, 0), al=(0, 0), ar=(0, 0), body=(0, 0), head=(0, 0)) -> dict:
    """Legs first, then arms / torso / head riding on a shared `body` offset."""
    bx, by = body
    return {"ops": [
        _band_op("leg_l", ll[0], ll[1]),
        _band_op("leg_r", lr[0], lr[1]),
        _band_op("arm_l", bx + al[0], by + al[1]),
        _band_op("arm_r", bx + ar[0], by + ar[1]),
        _band_op("torso", bx, by),
        _band_op("head", bx + head[0], by + head[1]),
    ]}


def _mech_ops(ll=(0.0, 0, 0), lr=(0.0, 0, 0), back=(0, 0), head=(0, 0), cannon=(0, 0), body=(0, 0)) -> dict:
    """Legs (shear, dx, dy) first, then back arm / hull / head / arm cannon on a shared `body` offset."""
    bx, by = body
    return {"ops": [
        _band_op("leg_l", ll[1], ll[2], ll[0]),
        _band_op("leg_r", lr[1], lr[2], lr[0]),
        _band_op("arm_back", bx + back[0], by + back[1]),
        _band_op("torso", bx, by),
        _band_op("head", bx + head[0], by + head[1]),
        _band_op("cannon", bx + cannon[0], by + cannon[1]),
    ]}


def _vehicle_ops(body=(0, 0), wl=0, wr=0, flame=0) -> dict:
    """Exhaust (stretched `flame` extra rows), wings (vertical bank offsets), hull on top."""
    bx, by = body
    ops = [_band_op("thrust", bx, by + i) for i in range(flame + 1)]
    ops += [_band_op("wing_l", bx, by + wl), _band_op("wing_r", bx, by + wr), _band_op("hull", bx, by)]
    return {"ops": ops}


BAND_RIGS: dict[str, dict] = {
    "topdown": {
        "bands": [
            ("head", [0.0, 0.0, 1.0, 0.44]),
            ("arm_l", [0.0, 0.44, 0.30, 0.75]),
            ("torso", [0.30, 0.44, 0.70, 0.75]),
            ("arm_r", [0.70, 0.44, 1.0, 0.75]),
            ("leg_l", [0.0, 0.75, 0.50, 1.0]),
            ("leg_r", [0.50, 0.75, 1.0, 1.0]),
        ],
        "order": ("leg_l", "leg_r", "arm_l", "arm_r", "torso", "head"),
        "pivots": {},
        "frames": {
            "idle": _topdown_ops(),
            "idle_1": _topdown_ops(body=(0, 1)),
            "idle_2": _topdown_ops(body=(0, 1), head=(0, 1)),
            "idle_3": _topdown_ops(head=(0, 1)),
            "walk_0": _topdown_ops(ll=(0, -2), ar=(0, -1)),
            "walk_1": _topdown_ops(ll=(0, -1), body=(0, 1)),
            "walk_2": _topdown_ops(lr=(0, -2), al=(0, -1)),
            "walk_3": _topdown_ops(lr=(0, -1), body=(0, 1)),
            "windup": _topdown_ops(al=(0, 1), ar=(0, -3)),
            "attack": _topdown_ops(al=(0, -1), ar=(0, 1), body=(0, 1)),
            "recover": _topdown_ops(ar=(0, -1)),
            "hurt": _topdown_ops(ll=(0, -1), lr=(0, -1), al=(1, 0), ar=(-1, 0), body=(0, -1)),
        },
    },
    "mech": {
        "bands": [
            ("head", [0.0, 0.0, 1.0, 0.30]),
            ("arm_back", [0.0, 0.30, 0.30, 0.62]),
            ("torso", [0.30, 0.30, 0.66, 0.62]),
            ("cannon", [0.66, 0.30, 1.0, 0.62]),
            ("leg_l", [0.0, 0.62, 0.50, 1.0]),
            ("leg_r", [0.50, 0.62, 1.0, 1.0]),
        ],
        "order": ("leg_l", "leg_r", "arm_back", "torso", "head", "cannon"),
        "pivots": {"leg_l": 0.62, "leg_r": 0.62},
        "frames": {
            "idle": _mech_ops(),
            "idle_1": _mech_ops(back=(0, 1), head=(0, 1), cannon=(0, 1)),
            "idle_2": _mech_ops(back=(0, 1), head=(0, 1), cannon=(0, 1), body=(0, 1)),
            "idle_3": _mech_ops(head=(0, 1), body=(0, 1)),
            "walk_0": _mech_ops(ll=(-0.15, -1, -2), lr=(0.08, 1, 0)),
            "walk_1": _mech_ops(body=(0, 1)),
            "walk_2": _mech_ops(ll=(-0.08, -1, 0), lr=(0.15, 1, -2)),
            "walk_3": _mech_ops(cannon=(0, 1), body=(0, 1)),
            "windup": _mech_ops(back=(0, 1), cannon=(0, -2)),
            "fire": _mech_ops(cannon=(-1, 0), body=(-1, 0)),
            "recover": _mech_ops(cannon=(0, -1)),
            "hurt": _mech_ops(ll=(0.0, -1, -1), lr=(0.0, -1, -1), head=(-1, 0), body=(-1, -1)),
        },
    },
    "vehicle": {
        "bands": [
            ("wing_l", [0.0, 0.0, 0.40, 0.82]),
            ("hull", [0.40, 0.0, 0.60, 0.82]),
            ("wing_r", [0.60, 0.0, 1.0, 0.82]),
            ("thrust", [0.0, 0.82, 1.0, 1.0]),
        ],
        "order": ("thrust", "wing_l", "wing_r", "hull"),
        "pivots": {},
        "frames": {
            "idle": _vehicle_ops(),
            "idle_1": _vehicle_ops(body=(0, -1)),
            "thrust_0": _vehicle_ops(flame=1),
            "thrust_1": _vehicle_ops(flame=2),
            "bank_left": _vehicle_ops(body=(-1, 0), wl=1, wr=-1),
            "bank_right": _vehicle_ops(body=(1, 0), wl=-1, wr=1),
        },
    },
}


def _band_boxes(rig: str, w: int, h: int) -> dict[str, tuple[int, int, int, int]]:
    return {
        name: (int(round(x0 * w)), int(round(y0 * h)), int(round(x1 * w)), int(round(y1 * h)))
        for name, (x0, y0, x1, y1) in BAND_RIGS[rig]["bands"]
    }


def _muzzle_flash(frame: Image.Image, box: tuple[int, int, int, int], color: tuple[int, int, int, int]) -> None:
    """Paint a 2px flash just past the forward-most opaque column of `box` (canonical facing right)."""
    w, h = frame.size
    px = frame.load()
    x0, y0, x1, y1 = box
    cols = [x for x in range(max(0, x0), min(w, x1)) if any(px[x, y][3] >= 128 for y in range(max(0, y0), min(h, y1)))]
    if not cols:
        return
    tip = max(cols)
    rows = [y for y in range(max(0, y0), min(h, y1)) if px[tip, y][3] >= 128]
    if tip + 1 > w - 2:
        return
    for y in rows:
        px[tip + 1, y] = color
    if tip + 2 <= w - 2:
        px[tip + 2, rows[len(rows) // 2]] = color


def _anim_bands(master: Image.Image, rig: str, facing: str | None = None) -> dict[str, Image.Image]:
    """Render a proportional band rig (`BAND_RIGS`) with pixel-locked part offsets/shears."""
    spec = BAND_RIGS[rig]
    canonical = RIG_CANONICAL_FACING[rig]
    flip = canonical is not None and facing is not None and facing != canonical
    src = master.transpose(Image.FLIP_LEFT_RIGHT) if flip else master
    core = _strip_outline(src)
    core_arr = np.asarray(core).copy()
    solid = core_arr[..., 3] >= 128
    w, h = core.size
    boxes = _band_boxes(rig, w, h)
    selections: dict[str, np.ndarray] = {}
    part_ids: dict[str, int] = {}
    part_id_map = np.zeros((h, w), dtype=np.int32)
    for pid, (pname, (x0, y0, x1, y1)) in enumerate(boxes.items(), start=1):
        sel = np.zeros_like(solid)
        sel[max(0, y0):min(h, y1), max(0, x0):min(w, x1)] = True
        sel &= solid
        selections[pname] = sel
        part_ids[pname] = pid
        part_id_map[sel] = pid
    seam_edges, vert_adj = _part_seam_info(part_id_map)
    hi = _extract_accent_colors(core)[3]
    frames: dict[str, Image.Image] = {}
    for fname, fr in spec["frames"].items():
        if fname == "idle":
            frames[fname] = _ink(core)
            continue
        f_arr = np.zeros_like(core_arr)
        frame_pid = np.zeros((h, w), dtype=np.int32)
        frame_src_y = np.full((h, w), -1, dtype=np.int32)
        frame_moved = np.zeros((h, w), dtype=bool)
        landed_x = np.full((h, w), -1, dtype=np.int32)
        landed_y = np.full((h, w), -1, dtype=np.int32)
        landed_order = np.full((h, w), -1, dtype=np.int32)
        for step, op in enumerate(fr["ops"], start=1):
            pname = op["part"]
            box = boxes[pname]
            pv = spec["pivots"].get(pname)
            pivot = box[1] if pv is None else int(round(pv * h))
            _paint_part_pixels(
                core_arr, f_arr, selections[pname], pivot, op["shear_x"], op["dx"], op["dy"],
                pid=part_ids[pname], order=step, frame_pid=frame_pid, frame_src_y=frame_src_y,
                frame_moved=frame_moved, landed_x=landed_x, landed_y=landed_y, landed_order=landed_order,
            )
        _seal_part_seams(
            core_arr, part_id_map, f_arr, frame_pid, frame_src_y, frame_moved,
            seam_edges, vert_adj, landed_x, landed_y, landed_order,
        )
        f = Image.fromarray(f_arr, "RGBA")
        if rig == "mech" and fname == "fire":
            _muzzle_flash(f, boxes["cannon"], hi)
        frames[fname] = _ink(f)
    if flip:
        frames = {k: v.transpose(Image.FLIP_LEFT_RIGHT) for k, v in frames.items()}
    return frames


def _number(v, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise InputError(f"{what} must be a number, got {v!r}")
    return float(v)


def _param_error(exc: InputError, param: str) -> InputError:
    """`exc` with ``error.param`` set to `param` unless it already names one."""
    exc.extra.setdefault("param", param)
    return exc


def validate_rig_spec(spec: dict) -> dict:
    """Validate a JSON rig spec and return a normalized copy (raises ValueError with a clear message;
    ``error.param`` is ``rig_spec``)."""
    try:
        return _validate_rig_spec(spec)
    except InputError as exc:
        raise _param_error(exc, "rig_spec")


def _validate_rig_spec(spec: dict) -> dict:
    if not isinstance(spec, dict):
        raise InputError("rig spec must be a JSON object")
    name = spec.get("name", "custom")
    if not isinstance(name, str) or not name:
        raise InputError("rig 'name' must be a non-empty string")
    canonical = spec.get("canonical_facing", "right")
    if canonical not in ("left", "right"):
        raise InputError(f"rig 'canonical_facing' must be 'left' or 'right', got {canonical!r}")
    units = spec.get("units")
    if units not in (None, "ratio", "px"):
        raise InputError(f"rig 'units' must be 'ratio' or 'px', got {units!r}")
    fps = spec.get("fps", 8)
    if isinstance(fps, bool) or not isinstance(fps, int) or fps < 1:
        raise InputError(f"rig 'fps' must be a positive integer, got {fps!r}")

    parts = spec.get("parts")
    if not isinstance(parts, dict) or not parts:
        raise InputError("rig 'parts' must be a non-empty object of {name: {\"box\": [x0, y0, x1, y1]}}")
    norm_parts: dict[str, dict] = {}
    for pname, part in parts.items():
        if not isinstance(part, dict) or "box" not in part:
            raise InputError(f"part '{pname}' needs a 'box': [x0, y0, x1, y1]")
        box = part["box"]
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            raise InputError(f"part '{pname}' box must be [x0, y0, x1, y1], got {box!r}")
        vals = [_number(v, f"part '{pname}' box value") for v in box]
        if min(vals) < 0 or vals[2] <= vals[0] or vals[3] <= vals[1]:
            raise InputError(f"part '{pname}' box must satisfy 0 <= x0 < x1 and 0 <= y0 < y1, got {box!r}")
        entry: dict = {"box": vals}
        if part.get("pivot_y") is not None:
            entry["pivot_y"] = _number(part["pivot_y"], f"part '{pname}' pivot_y")
        norm_parts[pname] = entry

    frames = spec.get("frames")
    if not isinstance(frames, dict) or not frames:
        raise InputError("rig 'frames' must be a non-empty object of {frame_name: {\"ops\": [...]}}")
    norm_frames: dict[str, dict] = {}
    for fname, frame in frames.items():
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_\-]*", fname):
            raise InputError(f"frame name '{fname}' must use only letters, digits, '_' and '-'")
        ops = frame.get("ops") if isinstance(frame, dict) else None
        if not isinstance(ops, list) or not ops:
            raise InputError(f"frame '{fname}' needs a non-empty 'ops' list")
        norm_ops: list[dict] = []
        for i, op in enumerate(ops):
            where = f"frame '{fname}' op {i}"
            if not isinstance(op, dict) or op.get("part") not in norm_parts:
                got = op.get("part") if isinstance(op, dict) else op
                raise InputError(f"{where}: unknown part {got!r}; defined parts: {', '.join(norm_parts)}")
            unknown = set(op) - {"part", "dx", "dy", "shear_x", "pivot_y"}
            if unknown:
                raise InputError(f"{where}: unknown keys {sorted(unknown)} (allowed: part, dx, dy, shear_x, pivot_y)")
            entry = {
                "part": op["part"],
                "dx": int(round(_number(op.get("dx", 0), f"{where} dx"))),
                "dy": int(round(_number(op.get("dy", 0), f"{where} dy"))),
                "shear_x": _number(op.get("shear_x", 0.0), f"{where} shear_x"),
            }
            if op.get("pivot_y") is not None:
                entry["pivot_y"] = _number(op["pivot_y"], f"{where} pivot_y")
            norm_ops.append(entry)
        norm_frames[fname] = {"ops": norm_ops}

    out = {
        "name": name,
        "canonical_facing": canonical,
        "units": units,
        "fps": fps,
        "parts": norm_parts,
        "frames": norm_frames,
    }
    animations = spec.get("animations")
    if animations is not None:
        if not isinstance(animations, dict):
            raise InputError("rig 'animations' must be an object of {name: {\"frames\": [...]}}")
        norm_anims: dict[str, dict] = {}
        for aname, anim in animations.items():
            seq = anim.get("frames") if isinstance(anim, dict) else anim
            if not isinstance(seq, list) or not seq:
                raise InputError(f"animation '{aname}' needs a non-empty 'frames' list")
            missing = [f for f in seq if f not in norm_frames]
            if missing:
                raise InputError(f"animation '{aname}' references undefined frames: {', '.join(map(str, missing))}")
            a_fps = anim.get("fps", fps) if isinstance(anim, dict) else fps
            if isinstance(a_fps, bool) or not isinstance(a_fps, (int, float)) or a_fps <= 0:
                raise InputError(f"animation '{aname}' fps must be a positive number, got {a_fps!r}")
            loop = anim.get("loop", aname not in ONE_SHOT_ANIMATIONS) if isinstance(anim, dict) else True
            norm_anims[aname] = {"frames": list(seq), "fps": a_fps, "loop": bool(loop)}
            dur = anim.get("durations") if isinstance(anim, dict) else None
            if dur is not None:
                if (not isinstance(dur, list) or len(dur) != len(seq)
                        or any(isinstance(d, bool) or not isinstance(d, int) or d < 1 for d in dur)):
                    raise InputError(f"animation '{aname}' durations must be a list of {len(seq)} positive "
                                     f"integers (ticks of its fps), got {dur!r}")
                norm_anims[aname]["durations"] = list(dur)
        out["animations"] = norm_anims
    return out


def load_rig_file(path: str) -> dict:
    """Load and validate a JSON rig file (``error.param`` ``rig_file``)."""
    with open(path, encoding="utf-8") as fh:
        try:
            spec = json.load(fh)
        except json.JSONDecodeError as exc:
            raise InputError(f"rig file {path} is not valid JSON: {exc}", param="rig_file", path=os.fspath(path)) from exc
    try:
        return _validate_rig_spec(spec)
    except InputError as exc:
        raise _param_error(exc, "rig_file")


def _anim_custom(master: Image.Image, spec: dict, facing: str | None, wanted: list[str]) -> dict[str, Image.Image]:
    """Composite the frames of a validated JSON rig spec."""
    flip = facing is not None and facing != spec["canonical_facing"]
    src = master.transpose(Image.FLIP_LEFT_RIGHT) if flip else master
    core = _strip_outline(src)
    core_arr = np.asarray(core).copy()
    solid = core_arr[..., 3] >= 128
    w, h = core.size

    resolved: dict[str, tuple[tuple[int, int, int, int], bool]] = {}
    selections: dict[str, np.ndarray] = {}
    part_ids: dict[str, int] = {}
    part_id_map = np.zeros((h, w), dtype=np.int32)
    for pid, (pname, part) in enumerate(spec["parts"].items(), start=1):
        vals = part["box"]
        as_px = spec["units"] == "px" or (spec["units"] is None and max(vals) > 1.0)
        if as_px:
            box = tuple(int(round(v)) for v in vals)
        else:
            box = (
                int(round(vals[0] * w)),
                int(round(vals[1] * h)),
                int(round(vals[2] * w)),
                int(round(vals[3] * h)),
            )
        if box[2] <= box[0] or box[3] <= box[1]:
            raise InputError(f"part '{pname}' box {vals} is empty on a {w}x{h} sprite", param="rig_spec")
        resolved[pname] = (box, as_px)
        sel = np.zeros_like(solid)
        sel[max(0, box[1]):min(h, box[3]), max(0, box[0]):min(w, box[2])] = True
        sel &= solid
        selections[pname] = sel
        part_ids[pname] = pid
        part_id_map[sel] = pid
    seam_edges, vert_adj = _part_seam_info(part_id_map)

    def _pivot(value: float | None, pname: str) -> int:
        box, as_px = resolved[pname]
        if value is None:
            return box[1]
        return int(round(value if as_px else value * h))

    frames: dict[str, Image.Image] = {}
    for fname in wanted:
        f_arr = np.zeros_like(core_arr)
        frame_pid = np.zeros((h, w), dtype=np.int32)
        frame_src_y = np.full((h, w), -1, dtype=np.int32)
        frame_moved = np.zeros((h, w), dtype=bool)
        landed_x = np.full((h, w), -1, dtype=np.int32)
        landed_y = np.full((h, w), -1, dtype=np.int32)
        landed_order = np.full((h, w), -1, dtype=np.int32)
        for step, op in enumerate(spec["frames"][fname]["ops"], start=1):
            pname = op["part"]
            pivot = _pivot(op.get("pivot_y", spec["parts"][pname].get("pivot_y")), pname)
            _paint_part_pixels(
                core_arr, f_arr, selections[pname], pivot, op["shear_x"], op["dx"], op["dy"],
                pid=part_ids[pname], order=step, frame_pid=frame_pid, frame_src_y=frame_src_y,
                frame_moved=frame_moved, landed_x=landed_x, landed_y=landed_y, landed_order=landed_order,
            )
        if not (f_arr[..., 3] >= 128).any():
            raise InputError(f"frame '{fname}' is empty: its parts cover no opaque master pixels", param="rig_spec")
        _seal_part_seams(
            core_arr, part_id_map, f_arr, frame_pid, frame_src_y, frame_moved,
            seam_edges, vert_adj, landed_x, landed_y, landed_order,
        )
        f = _ink(Image.fromarray(f_arr, "RGBA"))
        frames[fname] = f.transpose(Image.FLIP_LEFT_RIGHT) if flip else f
    return frames


def _select_frames(available: list[str], animations: dict[str, dict], frames_filter: list[str] | None) -> list[str]:
    """Resolve a filter of frame and/or animation names to frame names in canonical order.

    An animation name selects every frame of that animation, even when a frame has the same name
    (``idle`` -> ``idle`` + ``breath`` on rigs whose idle animation breathes, ``attack`` -> ``windup``
    + ``attack``); any other token must name a single frame.
    """
    if not frames_filter:
        return list(available)
    wanted: set[str] = set()
    for token in frames_filter:
        if token in animations:
            wanted.update(f for f in animations[token]["frames"] if f in available)
        elif token in available:
            wanted.add(token)
        else:
            raise InputError(
                f"unknown frame or animation '{token}'; frames: {', '.join(available)}; "
                f"animations: {', '.join(animations)}",
                param="frames",
            )
    return [f for f in available if f in wanted]


def animate_image(
    master: Image.Image,
    rig: str | None,
    facing: str | None = None,
    rig_spec: dict | None = None,
    frames: list[str] | None = None,
    *,
    archetype: str | None = None,
) -> tuple[dict[str, Image.Image], dict]:
    """Synthesize pixel-locked frames in memory and return `(frames, rig_meta)`.

    `frames` maps canonical frame names to RGBA images the size of `master`. `rig_meta` carries
    `rig`, `facing`, `size`, the ordered `frames` names and per-animation timing (`animations`:
    `{name: {"frames": [...], "fps": n, "loop": bool, "durations"?: [ticks per frame], "stride_px"?: px}}`;
    `stride_px` rides on a looping walk / run / charge of a legged keyframe rig: how far the planted foot
    travels per cycle, so an engine that moves the actor at ``stride_px * fps / ticks per cycle`` px/s keeps
    the feet from sliding). Pass
    `rig_spec` (a JSON rig dict) to use a data-driven rig instead of a built-in one; `frames` keeps
    only the named frames or animations (e.g. `["idle", "walk"]`).

    The ``humanoid``, ``quadruped`` and ``blob`` rigs pose the master with the skeleton of its
    blockout (:mod:`mode8.keyframes`): the master is matched to the rig's blockouts (or to
    `archetype`, e.g. ``"knight_right"``, when given) and `facing` is detected from the match when
    left as None. ``rig_meta`` then also has ``method: "keyframes"``, the matched ``archetype`` and
    ``fit: {"iou", "mode"}`` (silhouette overlap with the blockout; below 0.5 a warning suggests a
    painted parts map). Other rigs report ``method: "bands"``, custom rigs ``"custom"``.
    """
    frames_filter = frames
    if facing not in (None, "left", "right"):
        raise InputError(f"facing must be 'left' or 'right', got {facing!r}", param="facing")
    if archetype is not None:
        from .drafts import ARCHETYPES

        if archetype not in ARCHETYPES:
            raise InputError(f"unknown archetype '{archetype}'; choose from {', '.join(ARCHETYPES)}",
                             param="archetype")
    master = master.convert("RGBA")
    token = _INK.set(own_outline_color(master) or _BLACK)
    try:
        return _animate_image(master, rig, facing, rig_spec, frames_filter, archetype)
    finally:
        _INK.reset(token)


def _keyframe_frames(master: Image.Image, rig: str, wanted: list[str], facing: str | None,
                     archetype: str | None, loops: dict[str, list[str]] | None = None
                     ) -> tuple[dict[str, Image.Image], dict]:
    from .keyframes import animate_keyframes

    if archetype is not None:
        from .drafts import ARCHETYPE_INFO

        want_rig = ARCHETYPE_INFO[archetype]["rig"]
        if want_rig != rig:
            raise InputError(f"archetype '{archetype}' uses the '{want_rig}' rig, not '{rig}'", param="archetype")
    core = _strip_outline(master)
    flip = rig == "blob" and facing == "left"   # the blob is symmetric: mirror the lean only
    if flip:
        core = core.transpose(Image.FLIP_LEFT_RIGHT)
    raw, info = animate_keyframes(core, rig, wanted, facing=None if rig == "blob" else facing,
                                  archetype=archetype, loops=loops)
    frames = {}
    for name in wanted:
        im = _ink(raw[name])
        frames[name] = im.transpose(Image.FLIP_LEFT_RIGHT) if flip else im
    return frames, info


def _animate_image(master: Image.Image, rig: str | None, facing: str | None, rig_spec: dict | None,
                   frames_filter: list[str] | None, archetype: str | None = None) -> tuple[dict[str, Image.Image], dict]:
    extra: dict = {}
    strides: dict[str, float] = {}
    if rig_spec is not None:
        spec = validate_rig_spec(rig_spec)
        available = list(spec["frames"])
        animations = spec.get("animations") or infer_animations(available, spec["fps"])
        wanted = _select_frames(available, animations, frames_filter)
        frames = _anim_custom(master, spec, facing, wanted)
        rig_name, custom = spec["name"], True
        canonical = spec["canonical_facing"]
        out_facing = facing or canonical
        extra["method"] = "custom"
    else:
        meta = get_rig_metadata(rig)  # raises on unknown rig
        available, animations = meta["frames"], meta["animations"]
        wanted = _select_frames(available, animations, frames_filter)
        canonical = meta["canonical_facing"]
        if rig in KEYFRAME_RIGS:
            loops = {a: v["frames"] for a, v in animations.items()
                     if v.get("loop") and all(f in wanted for f in v["frames"])}
            frames, info = _keyframe_frames(master, rig, wanted, facing, archetype, loops)
            strides = info.get("strides") or {}
            out_facing = facing or canonical
            if rig != "blob" and info.get("archetype"):
                from .drafts import ARCHETYPE_INFO

                out_facing = facing or ARCHETYPE_INFO[info["archetype"]]["facing"] or canonical
            extra.update(method="keyframes", archetype=info.get("archetype"), fit=info.get("fit"))
            if (info.get("fit") or {}).get("iou", 1.0) < 0.5:
                extra["warnings"] = [
                    f"the master matches the {rig} blockout poorly (silhouette overlap "
                    f"{info['fit']['iou']:.2f}); limbs may be split in the wrong place: paint a parts map "
                    "(mode8 parts) for exact limbs"]
        else:
            built = _anim_bands(master, rig, facing=facing)
            frames = {name: built[name] for name in wanted}
            out_facing = (facing or canonical) if canonical else None
            extra["method"] = "bands"
        rig_name, custom = rig, False
        if canonical is None:
            out_facing = None

    kept = set(frames)
    anims_out: dict[str, dict] = {}
    for aname, anim in animations.items():
        seq = [f for f in anim["frames"] if f in kept]
        if seq:
            entry = {"frames": seq, "fps": anim["fps"], "loop": anim["loop"]}
            if anim.get("durations"):
                dur = dict(zip(anim["frames"], anim["durations"]))
                ticks = [dur[f] for f in seq]
                if any(t != 1 for t in ticks):  # stored only when some frame is held longer (T2 contract)
                    entry["durations"] = ticks
            if aname in strides and seq == list(anim["frames"]):
                entry["stride_px"] = strides[aname]
            anims_out[aname] = entry
    rig_meta = {
        "rig": rig_name,
        "custom": custom,
        "facing": out_facing,
        "canonical_facing": canonical,
        "size": [master.width, master.height],
        "frames": list(frames),
        "animations": anims_out,
        **extra,
    }
    return frames, rig_meta


def _anim_groups(animations, frame_names: list[str]) -> list[tuple[str, list[str]]]:
    """Normalize `animations` ({name: {"frames": [...]}} / {name: [...]} / [(name, [...])]) to groups."""
    if not animations:
        return []
    pairs = animations.items() if isinstance(animations, dict) else animations
    known = set(frame_names)
    groups: list[tuple[str, list[str]]] = []
    for aname, anim in pairs:
        seq = anim.get("frames", []) if isinstance(anim, dict) else anim
        seq = [str(f) for f in (seq or []) if str(f) in known]
        if seq:
            groups.append((str(aname), seq))
    return groups


def save_anim_sheet(
    master: Image.Image | None,
    frames: dict[str, Image.Image],
    stem: str,
    sheet_path: str,
    *,
    scale: int | None = None,
    animations=None,
    max_cols: int = 12,
    max_width: int = 1600,
    status: dict[str, str] | None = None,
    header: str | None = None,
) -> str:
    """Save a zoomed, labeled, auto-wrapping animation contact sheet PNG for inline visual inspection.

    The master (when given) comes first, then every frame; with `animations` each animation gets its
    own banner-headed section. Delegates to :func:`mode8.sheet.render_contact_sheet`.
    """
    from .sheet import render_contact_sheet

    items: list[tuple[str, Image.Image]] = [(stem, master)] if master is not None else []
    items += [(f"{stem}_{k}", v) for k, v in frames.items()]
    groups = [(a, [f"{stem}_{f}" for f in seq]) for a, seq in _anim_groups(animations, list(frames))]
    if status:
        status = {(k if k == stem or k.startswith(stem + "_") else f"{stem}_{k}"): v for k, v in status.items()}
    render_contact_sheet(items, sheet_path, scale=scale, max_width=max_width, max_cols=max_cols,
                         groups=groups or None, status=status, header=header if header is not None else stem)
    return sheet_path


# --------------------------------------------------------------------------------------------
# Timing sidecar: `<out_dir>/<prefix>.anim.json`, written next to the frames `anim` renders
# --------------------------------------------------------------------------------------------

TIMING_SIDECAR_SCHEMA = "mode8.anim/1"
TIMING_SIDECAR_SUFFIX = ".anim.json"


def timing_sidecar_path(out_dir: str | os.PathLike, stem: str) -> str:
    """Path of the timing sidecar `mode8 anim` writes for frames ``<out_dir>/<stem>_<frame>.png``."""
    return os.path.join(os.fspath(out_dir), f"{stem}{TIMING_SIDECAR_SUFFIX}")


def write_timing_sidecar(out_dir: str | os.PathLike, stem: str, frame_files: dict[str, str], rig_meta: dict) -> str:
    """Write ``<out_dir>/<stem>.anim.json`` recording the timing of one `anim` run and return its path.

    The document is ``{"schema": "mode8.anim/1", "mode8_version", "rig", "facing", "size", "prefix",
    "frames": {frame: png basename}, "animations": {anim: {"frames", "fps", "loop", "durations"?,
    "stride_px"?}}}`` (frame names canonical). ``stride_px`` (a walk / run / charge of a legged keyframe
    rig) is the distance the planted foot travels per cycle: move the actor ``stride_px`` per cycle
    (``stride_px * fps / sum(durations)`` px/s) and its feet stay planted. `mode8 export` and
    `mode8 import` of those PNGs read it, so the per-animation fps / loop survive instead of being
    re-inferred from frame names; ``export --animations`` also accepts it.
    """
    from . import __version__
    from ._fsio import write_json

    doc = {
        "schema": TIMING_SIDECAR_SCHEMA,
        "mode8_version": __version__,
        "rig": rig_meta.get("rig"),
        "facing": rig_meta.get("facing"),
        "size": list(rig_meta.get("size") or []),
        "prefix": stem,
        "frames": {name: os.path.basename(os.fspath(path)) for name, path in frame_files.items()},
        "animations": copy.deepcopy(rig_meta.get("animations") or {}),
    }
    path = timing_sidecar_path(out_dir, stem)
    write_json(path, doc)
    return path


def animate_sprite(
    master_path: str,
    rig: str | None,
    out_dir: str,
    prefix: str | None = None,
    facing: str | None = None,
    sheet_path: str | None = None,
    rig_file: str | None = None,
    frames_filter: list[str] | None = None,
    *,
    archetype: str | None = None,
) -> dict:
    """Generate pixel-locked animation frames from a single master sprite PNG.

    Writes `<out_dir>/<prefix>_<frame>.png` for every frame plus the timing sidecar
    `<out_dir>/<prefix>.anim.json` (:func:`write_timing_sidecar`; result key ``timing_sidecar``).
    `rig_file` (a JSON rig, see the module docstring) takes precedence over the built-in `rig` name.
    """
    rig_spec = load_rig_file(rig_file) if rig_file else None
    if rig_spec is None and rig not in RIGS:
        raise InputError(f"unknown rig '{rig}'; choose from {', '.join(RIGS)}", param="rig")
    mp = pathlib.Path(master_path)
    master = Image.open(mp).convert("RGBA")
    stem = prefix or mp.stem
    try:
        frames, rig_meta = animate_image(master, rig, facing=facing, rig_spec=rig_spec, frames=frames_filter,
                                         archetype=archetype)
    except InputError as exc:
        if rig_file and exc.extra.get("param") == "rig_spec":  # the caller named a rig file, not a spec
            exc.extra["param"] = "rig_file"
        raise

    os.makedirs(out_dir, exist_ok=True)
    written: list[str] = []
    for suffix, im in frames.items():
        fp = os.path.join(out_dir, f"{stem}_{suffix}.png")
        im.save(fp)
        written.append(fp)
    sidecar = write_timing_sidecar(out_dir, stem, dict(zip(frames, written)), rig_meta)

    if sheet_path:
        save_anim_sheet(master, frames, stem, sheet_path, animations=rig_meta["animations"])

    return {
        "master": master_path,
        "rig": rig_meta["rig"],
        "rig_file": rig_file,
        "facing": rig_meta["facing"],
        "size": rig_meta["size"],
        "frames": written,
        "frame_names": rig_meta["frames"],
        "animations": rig_meta["animations"],
        "timing_sidecar": sidecar,
        "sheet": sheet_path,
        **{k: rig_meta[k] for k in ("method", "archetype", "fit", "warnings") if k in rig_meta},
    }
