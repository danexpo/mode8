"""mode8.anim: Zero-boiling pixel-locked part-rigged sprite animator.

Takes ONE approved master sprite PNG and synthesizes smooth, consistent multi-frame animation
cycles by locking the exact master head/torso/palette pixels and articulating legs, capes, arms,
tails, and boss crests using proportional body-part bands (works on any sprite size without
manual pixel-map inspection), then re-inking a crisp 1px #000000 outer outline.

Canonical frame names (the contract shared with `mode8.export` and the engine templates):

    humanoid        idle, walk_0..walk_3, jump, windup, attack, hurt
    quadruped       idle, run_0..run_3
    boss_quadruped  idle, breath, charge_0..charge_3, cast
    flyer           idle, bob, flare
    topdown         idle, breath, walk_0..walk_3, windup, attack, hurt   (3/4 top-down, facing down)
    mech            idle, breath, walk_0..walk_3, windup, fire, hurt     (side view, facing right)
    vehicle         idle, hover, thrust_0, thrust_1, bank_left, bank_right (top-down, facing up)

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
from PIL import Image, ImageDraw

from .errors import InputError
from .lint import add_outer_outline
from .pixelize import OUTLINE_DARK_L, OUTLINE_DARK_SHARE, outline_share, srgb_to_oklab

RIGS = ("humanoid", "quadruped", "boss_quadruped", "flyer", "topdown", "mech", "vehicle")

# Canonical frame grouping + timing per built-in rig. Frame order here is the canonical order.
RIG_ANIMATIONS: dict[str, dict[str, dict]] = {
    "humanoid": {
        "idle": {"frames": ["idle"], "fps": 4, "loop": True},
        "walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 8, "loop": True},
        "jump": {"frames": ["jump"], "fps": 8, "loop": False},
        "attack": {"frames": ["windup", "attack"], "fps": 10, "loop": False},
        "hurt": {"frames": ["hurt"], "fps": 8, "loop": False},
    },
    "quadruped": {
        "idle": {"frames": ["idle"], "fps": 4, "loop": True},
        "run": {"frames": ["run_0", "run_1", "run_2", "run_3"], "fps": 10, "loop": True},
    },
    "boss_quadruped": {
        "idle": {"frames": ["idle", "breath"], "fps": 2, "loop": True},
        "charge": {"frames": ["charge_0", "charge_1", "charge_2", "charge_3"], "fps": 10, "loop": True},
        "cast": {"frames": ["cast"], "fps": 6, "loop": False},
    },
    "flyer": {
        "idle": {"frames": ["idle", "bob"], "fps": 3, "loop": True},
        "flare": {"frames": ["flare"], "fps": 6, "loop": False},
    },
    "topdown": {
        "idle": {"frames": ["idle", "breath"], "fps": 3, "loop": True},
        "walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 8, "loop": True},
        "attack": {"frames": ["windup", "attack"], "fps": 10, "loop": False},
        "hurt": {"frames": ["hurt"], "fps": 8, "loop": False},
    },
    "mech": {
        "idle": {"frames": ["idle", "breath"], "fps": 3, "loop": True},
        "walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 7, "loop": True},
        "fire": {"frames": ["windup", "fire"], "fps": 10, "loop": False},
        "hurt": {"frames": ["hurt"], "fps": 8, "loop": False},
    },
    "vehicle": {
        "idle": {"frames": ["idle", "hover"], "fps": 4, "loop": True},
        "thrust": {"frames": ["thrust_0", "thrust_1"], "fps": 12, "loop": True},
        "bank": {"frames": ["bank_left", "bank_right"], "fps": 8, "loop": False},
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
}

# Animation names that play once instead of looping when grouping is inferred from frame names.
ONE_SHOT_ANIMATIONS = frozenset(
    {"jump", "fall", "land", "windup", "attack", "fire", "bank", "hurt", "hit", "cast", "flare", "death", "die", "open"}
)

# Animations whose poses intentionally lift the feet off the ground line (the built-in humanoid
# `jump` tucks and raises the legs, `hurt` is a knock-back hop; custom rigs use the same names), so
# `mode8.verify.check_animation_stability` checks only their horizontal drift, never foot drift.
AIRBORNE_ANIMATIONS = frozenset({"jump", "fall", "hurt", "hit", "knockback"})

# Single-frame poses that belong to a neighbouring animation: (animation, ordered frame sequence).
_SEQUENCE_MERGES = (
    ("attack", ("windup", "attack")),
    ("idle", ("idle", "breath")),
    ("idle", ("idle", "bob")),
    ("idle", ("idle", "hover")),
    ("fire", ("windup", "fire")),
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

    Numbered frames are ordered by their index; `idle` plays at half speed; known one-shot poses
    (jump, attack, hurt, ...) do not loop; `windup` + `attack` merge into one `attack` sequence
    (`windup` + `fire` into `fire` when there is no `attack`), `bank_left` + `bank_right` merge into
    `bank`, and `breath` / `bob` / `hover` join `idle`, matching the built-in rig metadata.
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
        if all(seqs.get(part) == [part] for part in seq):
            keys = list(seqs)
            first = min(keys.index(part) for part in seq)
            pos = sum(1 for k in keys[:first] if k not in seq)
            items = [(k, v) for k, v in seqs.items() if k not in seq]
            items.insert(pos, (target, list(seq)))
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


def _copy_region(src: Image.Image, dst: Image.Image, box: tuple[int, int, int, int], dx: int = 0, dy: int = 0) -> None:
    x0, y0, x1, y1 = box
    w, h = dst.size
    sp, dp = src.load(), dst.load()
    for y in range(max(0, y0), min(src.height, y1)):
        ny = y + dy
        if not (1 <= ny < h - 1):
            continue
        for x in range(max(0, x0), min(src.width, x1)):
            c = sp[x, y]
            if c[3] >= 128:
                nx = x + dx
                if 1 <= nx < w - 1:
                    dp[nx, ny] = c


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


def _anim_humanoid(master: Image.Image, facing: str = "right") -> dict[str, Image.Image]:
    """Generic proportional humanoid rig (canonicalized facing right, flipped back if facing left)."""
    flip = facing == "left"
    src = master.transpose(Image.FLIP_LEFT_RIGHT) if flip else master
    core = _strip_outline(src)
    w, h = core.size
    sh, base, acc, hi = _extract_accent_colors(core)

    # Proportional split coordinates (works for 24x32, 32x36, 48x48, etc.)
    y_neck = int(round(h * 0.33))
    y_hip = int(round(h * 0.69))
    x_cape = int(round(w * 0.40))
    x_mid = int(round(w * 0.53))
    x_arm = int(round(w * 0.72))

    def _walk(bob: int, cape_sh: float, ll: tuple[float, int, int], lr: tuple[float, int, int], arm_dy: int) -> Image.Image:
        f = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        _shear_region(core, f, (1, y_neck, x_cape, h - 4), y_pivot=y_neck, shear_x=cape_sh, dx=0, dy=bob)
        _shear_region(core, f, (max(1, x_cape - 4), y_hip, x_mid, h - 1), y_pivot=y_hip, shear_x=ll[0], dx=ll[1], dy=ll[2])
        _shear_region(core, f, (x_mid, y_hip, min(w - 1, x_arm + 3), h - 1), y_pivot=y_hip, shear_x=lr[0], dx=lr[1], dy=lr[2])
        _copy_region(core, f, (max(1, x_cape - 3), 1, x_arm + 1, y_hip + 1), dx=0, dy=bob)
        _copy_region(core, f, (x_arm + 1, 1, w - 1, y_neck), dx=0, dy=bob + arm_dy)       # a raised blade
        _copy_region(core, f, (x_arm, y_neck, w - 1, y_hip), dx=0, dy=bob + arm_dy)
        return _ink(f)

    w1 = _walk(0, -0.16, (-0.36, -1, 0), (+0.34, +1, 0), 0)
    w2 = _walk(-1, -0.05, (+0.12, +1, -1), (-0.10, -1, 0), 1)
    w3 = _walk(0, -0.20, (+0.40, +2, 0), (-0.38, -2, 0), -1)
    w4 = _walk(-1, -0.08, (-0.12, 0, 0), (+0.12, 0, -1), 0)

    # Jump: knees tucked up, cloak streaming horizontally back
    jmp = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    _shear_region(core, jmp, (1, y_neck, x_cape + 1, h - 5), y_pivot=y_neck, shear_x=-0.36, dx=-1, dy=-2)
    _shear_region(core, jmp, (max(1, x_cape - 4), y_hip, x_mid, h - 3), y_pivot=y_hip, shear_x=-0.24, dx=0, dy=-3)
    _shear_region(core, jmp, (x_mid, y_hip, min(w - 1, x_arm + 3), h - 3), y_pivot=y_hip, shear_x=+0.28, dx=1, dy=-4)
    _copy_region(core, jmp, (max(1, x_cape - 3), 1, x_arm + 1, y_hip + 1), dx=0, dy=-2)
    _copy_region(core, jmp, (x_arm + 1, 1, w - 1, y_neck), dx=0, dy=-3)
    _copy_region(core, jmp, (x_arm, y_neck, w - 1, y_hip - 2), dx=0, dy=-3)
    jmp = _ink(jmp)

    # Windup: arm raised back over shoulder
    wu = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    _shear_region(core, wu, (1, y_neck, x_cape, h - 4), y_pivot=y_neck, shear_x=-0.10, dx=0, dy=0)
    _shear_region(core, wu, (max(1, x_cape - 4), y_hip, x_mid, h - 1), y_pivot=y_hip, shear_x=-0.28, dx=-1, dy=0)
    _shear_region(core, wu, (x_mid, y_hip, min(w - 1, x_arm + 3), h - 1), y_pivot=y_hip, shear_x=+0.22, dx=1, dy=0)
    _copy_region(core, wu, (max(1, x_cape - 3), 1, x_arm + 1, y_hip + 1), dx=0, dy=0)
    d = ImageDraw.Draw(wu)
    d.line([(x_cape, y_neck + 1), (max(4, x_cape - 5), max(4, y_neck - 3)), (max(3, x_cape - 7), max(4, y_neck - 3))], fill=base, width=3)
    d.rectangle([max(2, x_cape - 8), max(3, y_neck - 4), max(4, x_cape - 6), max(5, y_neck - 2)], fill=hi)
    d.line([(max(3, x_cape - 7), max(5, y_neck - 2)), (max(2, x_cape - 9), y_neck + 4), (max(2, x_cape - 8), y_hip - 2)], fill=acc, width=2)
    wu = _ink(wu)

    # Attack lunge: arm extended horizontally forward
    atk = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    _shear_region(core, atk, (1, y_neck, x_cape, h - 4), y_pivot=y_neck, shear_x=-0.26, dx=-1, dy=1)
    _shear_region(core, atk, (max(1, x_cape - 4), y_hip, x_mid, h - 1), y_pivot=y_hip, shear_x=-0.38, dx=-2, dy=0)
    _shear_region(core, atk, (x_mid, y_hip, min(w - 1, x_arm + 3), h - 1), y_pivot=y_hip, shear_x=+0.34, dx=2, dy=0)
    _copy_region(core, atk, (max(1, x_cape - 3), 1, x_arm + 1, y_hip + 1), dx=1, dy=1)
    d2 = ImageDraw.Draw(atk)
    ay = y_neck + 2
    d2.rectangle([x_arm - 2, ay, w - 4, ay + 3], fill=base)
    d2.rectangle([x_arm - 2, ay + 2, w - 5, ay + 3], fill=sh)
    d2.rectangle([w - 4, ay, w - 2, ay + 3], fill=hi)
    atk = _ink(atk)

    # Hurt recoil
    hrt = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    _shear_region(core, hrt, (1, y_neck, x_cape, h - 4), y_pivot=y_neck, shear_x=+0.10, dx=-1, dy=-1)
    _shear_region(core, hrt, (max(1, x_cape - 4), y_hip, x_mid, h - 2), y_pivot=y_hip, shear_x=-0.15, dx=0, dy=-2)
    _shear_region(core, hrt, (x_mid, y_hip, min(w - 1, x_arm + 3), h - 2), y_pivot=y_hip, shear_x=+0.25, dx=1, dy=-2)
    _copy_region(core, hrt, (max(1, x_cape - 3), 1, x_arm + 1, y_hip + 1), dx=-1, dy=-1)
    _copy_region(core, hrt, (x_arm + 1, 1, w - 1, y_neck), dx=-1, dy=-3)
    _copy_region(core, hrt, (x_arm, y_neck, w - 1, y_hip - 2), dx=-1, dy=-3)
    hrt = _ink(hrt)

    frames = {
        "idle": _ink(core),
        "walk_0": w1,
        "walk_1": w2,
        "walk_2": w3,
        "walk_3": w4,
        "jump": jmp,
        "windup": wu,
        "attack": atk,
        "hurt": hrt,
    }
    if flip:
        frames = {k: v.transpose(Image.FLIP_LEFT_RIGHT) for k, v in frames.items()}
    return frames


def _anim_quadruped(master: Image.Image, facing: str = "left") -> dict[str, Image.Image]:
    """Generic proportional quadruped rig (canonicalized facing left)."""
    flip = facing == "right"
    src = master.transpose(Image.FLIP_LEFT_RIGHT) if flip else master
    core = _strip_outline(src)
    w, h = core.size
    y_leg = int(round(h * 0.61))
    x_fl = int(round(w * 0.36))
    x_fr = int(round(w * 0.50))
    x_br = int(round(w * 0.78))
    x_tail = int(round(w * 0.85))

    def _gallop(bdy: int, tdy: int, fl, fr, bl, br) -> Image.Image:
        f = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        _shear_region(core, f, (x_fl, y_leg, x_fr, h - 1), y_pivot=y_leg, shear_x=fr[0], dx=fr[1], dy=fr[2])
        _shear_region(core, f, (x_fr, y_leg, x_br, h - 1), y_pivot=y_leg, shear_x=br[0], dx=br[1], dy=br[2])
        _shear_region(core, f, (1, y_leg, x_fl + 1, h - 1), y_pivot=y_leg, shear_x=fl[0], dx=fl[1], dy=fl[2])
        _shear_region(core, f, (x_br, y_leg - 1, w - 1, h - 1), y_pivot=y_leg - 1, shear_x=bl[0], dx=bl[1], dy=bl[2])
        _copy_region(core, f, (1, 1, x_tail + 1, y_leg + 1), dx=0, dy=bdy)
        _copy_region(core, f, (x_tail, 1, w - 1, y_leg), dx=0, dy=bdy + tdy)
        return _ink(f)

    r1 = _gallop(-1, 1, (-0.52, -2, -1), (-0.24, -1, 0), (+0.42, +1, -1), (+0.20, 0, 0))
    r2 = _gallop(0, 0, (+0.24, +1, 0), (+0.38, +2, 0), (-0.34, -2, 0), (-0.20, -1, 0))
    r3 = _gallop(0, -1, (+0.42, +2, -1), (+0.10, 0, 0), (-0.42, -2, -1), (-0.10, 0, 0))
    r4 = _gallop(-1, 0, (-0.34, -1, -2), (-0.14, 0, -1), (+0.34, +1, -2), (+0.14, 0, -1))
    frames = {"idle": _ink(core), "run_0": r1, "run_1": r2, "run_2": r3, "run_3": r4}
    if flip:
        frames = {k: v.transpose(Image.FLIP_LEFT_RIGHT) for k, v in frames.items()}
    return frames


def _anim_boss_quadruped(master: Image.Image, facing: str = "left") -> dict[str, Image.Image]:
    """Generic proportional boss quadruped rig (idle breath + 4-frame lowered-head gallop + rear-up cast)."""
    flip = facing == "right"
    src = master.transpose(Image.FLIP_LEFT_RIGHT) if flip else master
    core = _strip_outline(src)
    w, h = core.size
    y_head = int(round(h * 0.50))
    y_body0 = int(round(h * 0.42))
    y_leg = int(round(h * 0.65))
    x_head = int(round(w * 0.52))
    x_torso0 = int(round(w * 0.30))
    x_fl = int(round(w * 0.36))
    x_fr = int(round(w * 0.51))
    x_br = int(round(w * 0.72))

    def _pose(hdx: int, hdy: int, bdy: int, fl, fr, br, bl) -> Image.Image:
        f = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        _shear_region(core, f, (x_fl, y_leg, x_fr, h - 1), y_pivot=y_leg, shear_x=fr[0], dx=fr[1], dy=fr[2])
        _shear_region(core, f, (x_fr, y_leg, x_br, h - 1), y_pivot=y_leg, shear_x=br[0], dx=br[1], dy=br[2])
        _shear_region(core, f, (1, y_leg - 1, x_fl + 1, h - 1), y_pivot=y_leg - 1, shear_x=fl[0], dx=fl[1], dy=fl[2])
        _shear_region(core, f, (x_br, y_leg - 1, w - 1, h - 1), y_pivot=y_leg - 1, shear_x=bl[0], dx=bl[1], dy=bl[2])
        _copy_region(core, f, (x_torso0, y_body0, w - 1, y_leg + 3), dx=0, dy=bdy)
        if hdy != 0:
            _copy_region(core, f, (int(w * 0.22), int(h * 0.36), int(w * 0.45), int(h * 0.56)), dx=hdx // 2, dy=hdy // 2)
        _copy_region(core, f, (1, 1, x_head, y_head), dx=hdx, dy=hdy)
        return _ink(f)

    sc = max(1.0, h / 72.0)
    d6 = int(round(6 * sc))
    d7 = int(round(7 * sc))
    d8 = int(round(8 * sc))
    frames = {
        "idle": _ink(core),
        "breath": _pose(0, -1, -1, (0, 0, 0), (0, 0, 0), (0, 0, 0), (0, 0, 0)),
        "charge_0": _pose(-3, d6, 1, (-0.30, -2, -2), (0, 0, 0), (0, 0, 0), (+0.15, +1, 0)),
        "charge_1": _pose(-4, d7, -1, (-0.42, -3, -3), (-0.18, -1, -1), (+0.22, +1, -1), (+0.38, +2, -2)),
        "charge_2": _pose(-4, d8, 1, (+0.22, +2, 0), (+0.32, +2, 0), (-0.28, -2, 0), (-0.20, -1, 0)),
        "charge_3": _pose(-3, d6, 0, (+0.36, +3, -1), (+0.10, +1, 0), (-0.35, -2, -2), (-0.15, -1, -1)),
        "cast": _pose(1, -3, -2, (-0.28, -2, -5), (-0.12, -1, -3), (+0.08, 0, 0), (+0.12, +1, 0)),
    }
    if flip:
        frames = {k: v.transpose(Image.FLIP_LEFT_RIGHT) for k, v in frames.items()}
    return frames


def _anim_flyer(master: Image.Image) -> dict[str, Image.Image]:
    """Pixel-locked idle + 1px hover bob + bright flare variant for floating/hanging sprites."""
    core = _strip_outline(master)
    w, h = core.size
    _, _, acc, hi = _extract_accent_colors(core)

    bob = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    _copy_region(core, bob, (1, 1, w - 1, h - 1), dx=0, dy=-1)
    bob = _ink(bob)

    idle = _ink(core)
    flare = idle.copy()
    px = flare.load()
    for y in range(h // 3, (2 * h) // 3):
        for x in range(w // 3, (2 * w) // 3):
            if px[x, y][3] >= 128 and px[x, y][:3] == acc[:3]:
                px[x, y] = hi
    return {"idle": idle, "bob": bob, "flare": flare}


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
            "breath": _topdown_ops(body=(0, 1)),
            "walk_0": _topdown_ops(ll=(0, -2), ar=(0, -1)),
            "walk_1": _topdown_ops(ll=(0, -1), body=(0, 1)),
            "walk_2": _topdown_ops(lr=(0, -2), al=(0, -1)),
            "walk_3": _topdown_ops(lr=(0, -1), body=(0, 1)),
            "windup": _topdown_ops(al=(0, 1), ar=(0, -3)),
            "attack": _topdown_ops(al=(0, -1), ar=(0, 1), body=(0, 1)),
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
            "breath": _mech_ops(back=(0, 1), head=(0, 1), cannon=(0, 1)),
            "walk_0": _mech_ops(ll=(-0.15, -1, -2), lr=(0.08, 1, 0)),
            "walk_1": _mech_ops(body=(0, 1)),
            "walk_2": _mech_ops(ll=(-0.08, -1, 0), lr=(0.15, 1, -2)),
            "walk_3": _mech_ops(cannon=(0, 1), body=(0, 1)),
            "windup": _mech_ops(back=(0, 1), cannon=(0, -2)),
            "fire": _mech_ops(cannon=(-1, 0), body=(-1, 0)),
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
            "hover": _vehicle_ops(body=(0, -1)),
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
    w, h = core.size
    boxes = _band_boxes(rig, w, h)
    hi = _extract_accent_colors(core)[3]
    frames: dict[str, Image.Image] = {}
    for fname, fr in spec["frames"].items():
        if fname == "idle":
            frames[fname] = _ink(core)
            continue
        f = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        for op in fr["ops"]:
            box = boxes[op["part"]]
            pv = spec["pivots"].get(op["part"])
            pivot = box[1] if pv is None else int(round(pv * h))
            _shear_region(core, f, box, y_pivot=pivot, shear_x=op["shear_x"], dx=op["dx"], dy=op["dy"])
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
    w, h = core.size

    resolved: dict[str, tuple[tuple[int, int, int, int], bool]] = {}
    for pname, part in spec["parts"].items():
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

    def _pivot(value: float | None, pname: str) -> int:
        box, as_px = resolved[pname]
        if value is None:
            return box[1]
        return int(round(value if as_px else value * h))

    frames: dict[str, Image.Image] = {}
    for fname in wanted:
        f = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        for op in spec["frames"][fname]["ops"]:
            pname = op["part"]
            pivot = _pivot(op.get("pivot_y", spec["parts"][pname].get("pivot_y")), pname)
            _shear_region(core, f, resolved[pname][0], y_pivot=pivot, shear_x=op["shear_x"], dx=op["dx"], dy=op["dy"])
        if f.getbbox() is None:
            raise InputError(f"frame '{fname}' is empty: its parts cover no opaque master pixels", param="rig_spec")
        f = _ink(f)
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
) -> tuple[dict[str, Image.Image], dict]:
    """Synthesize pixel-locked frames in memory and return `(frames, rig_meta)`.

    `frames` maps canonical frame names to RGBA images the size of `master`. `rig_meta` carries
    `rig`, `facing`, `size`, the ordered `frames` names and per-animation timing (`animations`:
    `{name: {"frames": [...], "fps": n, "loop": bool}}`). Pass `rig_spec` (a JSON rig dict) to use
    a data-driven rig instead of a built-in one; `frames` keeps only the named frames or
    animations (e.g. `["idle", "walk"]`).
    """
    frames_filter = frames
    if facing not in (None, "left", "right"):
        raise InputError(f"facing must be 'left' or 'right', got {facing!r}", param="facing")
    master = master.convert("RGBA")
    token = _INK.set(own_outline_color(master) or _BLACK)
    try:
        return _animate_image(master, rig, facing, rig_spec, frames_filter)
    finally:
        _INK.reset(token)


def _animate_image(master: Image.Image, rig: str | None, facing: str | None, rig_spec: dict | None,
                   frames_filter: list[str] | None) -> tuple[dict[str, Image.Image], dict]:
    if rig_spec is not None:
        spec = validate_rig_spec(rig_spec)
        available = list(spec["frames"])
        animations = spec.get("animations") or infer_animations(available, spec["fps"])
        wanted = _select_frames(available, animations, frames_filter)
        frames = _anim_custom(master, spec, facing, wanted)
        rig_name, custom = spec["name"], True
        canonical = spec["canonical_facing"]
        out_facing = facing or canonical
    else:
        meta = get_rig_metadata(rig)  # raises on unknown rig
        available, animations = meta["frames"], meta["animations"]
        wanted = _select_frames(available, animations, frames_filter)
        canonical = meta["canonical_facing"]
        if rig == "humanoid":
            built = _anim_humanoid(master, facing=facing or "right")
        elif rig == "quadruped":
            built = _anim_quadruped(master, facing=facing or "left")
        elif rig == "boss_quadruped":
            built = _anim_boss_quadruped(master, facing=facing or "left")
        elif rig in BAND_RIGS:
            built = _anim_bands(master, rig, facing=facing)
        else:
            built = _anim_flyer(master)
        frames = {name: built[name] for name in wanted}
        rig_name, custom = rig, False
        out_facing = (facing or canonical) if canonical else None

    kept = set(frames)
    anims_out: dict[str, dict] = {}
    for aname, anim in animations.items():
        seq = [f for f in anim["frames"] if f in kept]
        if seq:
            anims_out[aname] = {"frames": seq, "fps": anim["fps"], "loop": anim["loop"]}
    rig_meta = {
        "rig": rig_name,
        "custom": custom,
        "facing": out_facing,
        "canonical_facing": canonical,
        "size": [master.width, master.height],
        "frames": list(frames),
        "animations": anims_out,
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
    "frames": {frame: png basename}, "animations": {anim: {"frames", "fps", "loop"}}}`` (frame names
    canonical). `mode8 export` and `mode8 import` of those PNGs read it, so the per-animation fps / loop
    survive instead of being re-inferred from frame names; ``export --animations`` also accepts it.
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
        frames, rig_meta = animate_image(master, rig, facing=facing, rig_spec=rig_spec, frames=frames_filter)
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
    }
