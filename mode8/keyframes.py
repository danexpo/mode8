"""mode8.keyframes: keyframe poses for the blockouts, and pose transfer onto finished sprites.

Every side-view character blockout in :mod:`mode8.drafts` carries a small skeleton: bones with a
parent, a pivot (the joint) and a tip (the next joint), and each solid of the drawing rides one bone.
A **pose** sets bone directions, rotations and offsets; posing the vector blockout and re-lighting it
gives a keyframe blockout (`mode8 draft --pose`, :func:`posed_draft_image`) that is lit from the
top-left like the rest pose, so a key never looks pasted together.

The same skeleton animates a finished sprite (:func:`animate_keyframes`, used by `mode8 anim` for the
built-in rigs). The master is matched against the rig's blockouts (silhouette IoU at the master's
canvas, else fitted to its bounding box) and every opaque master pixel is assigned to the bone whose
solid covers it (nearest solid for pixels the blockout does not cover). Pixels a bone hides in the
master (the far thigh behind the near one) are inpainted once from that bone's own shading, so a
limb that swings away from another never leaves a hole. A frame then moves each bone's pixels as a
rigid part: integer translations for the head and torso (they stay pixel-identical, A4), RotSprite
rotations (scale2x three times, rotate, sample) for limbs, weapons, capes and tails, composited back
to front, joints closed, re-grounded on the master's foot line (A2) and re-inked with the master's
outline. A weapon is a bone that pivots in the hand, never a drawn primitive.

The slime has no skeleton: the ``blob`` rig deforms it (squash, stretch, lean) about its base while
its eyes, mouth and highlights move as one rigid piece.

Pose dictionaries (forward = the direction the figure faces; a left-facing drawing is mirrored):

``dir``   ``{bone: degrees}`` absolute direction of the bone (pivot -> tip): 0 straight down,
          positive toward forward, 180 straight up.
``rot``   ``{bone: degrees}`` rotation relative to the rest drawing, clockwise as seen on a
          right-facing figure (a foot at ``0`` stays flat).
``off``   ``{bone: (forward px, down px)}`` pivot offset in design pixels.
``front`` bones drawn on top of every other bone in this pose (a weapon swung in front).
``ground`` True (default): the lowest foot is planted on the master's foot line. False: airborne,
          the figure keeps the rest pose's position (the game moves the body).
``deform`` ``(sx, sy, lean, lift)`` for the blob rig: scale about the base, lean = forward shear per
          px of height, lift = design px above the ground.
Bones a pose does not name ride their parent rigidly.
"""
from __future__ import annotations

import copy
import functools
import math
from dataclasses import dataclass, field

import numpy as np
from PIL import Image

from .errors import InputError

# ---------------------------------------------------------------------------------------------
# Pose library
# ---------------------------------------------------------------------------------------------


def _P(dir=None, rot=None, off=None, front=(), ground=True, deform=None, flash=None) -> dict:
    return {"dir": dict(dir or {}), "rot": dict(rot or {}), "off": dict(off or {}), "front": tuple(front),
            "ground": ground, "deform": deform, "flash": flash}


def _legs(a, b, fa=0.0, fb=0.0) -> dict:
    """Leg directions: `a` = (thigh, shin) of the near leg, `b` of the far leg; `fa`/`fb` foot rotation."""
    return ({"thigh_n": a[0], "shin_n": a[1], "thigh_f": b[0], "shin_f": b[1]},
            {"foot_n": fa, "foot_f": fb})


def _biped(legs, rot=None, off=None, dir=None, **kw) -> dict:
    """`legs` = ((near (thigh, shin), far (thigh, shin)), near foot rot, far foot rot)."""
    (near, far), fa, fb = legs
    d, r = _legs(near, far, fa, fb)
    d.update(dir or {})
    r.update(rot or {})
    return _P(dir=d, rot=r, off=off, **kw)


# ---------------------------------------------------------------------------------------------
# The biped walk: foot targets solved onto the drawing's own legs (two-bone IK)
# ---------------------------------------------------------------------------------------------
#
# A 6-frame walk is two steps of three keys: contact (both feet on the foot line at the widest stride:
# the lead heel strikes, the trailing foot pushes off its toe), down (the weight drops onto the bent lead
# leg, the body is lowest, the back foot lifts) and passing (the support leg straightens, the body is
# highest, the swing foot passes under it). Frames 3..5 swap the legs, so frames 0 and 3 are contacts.
# The planted foot moves back by the same distance every frame (step / 3), so an engine that moves the
# actor at `stride_px` per cycle (:func:`walk_stride`) keeps that foot still on the ground.

# Leg phases of one cycle, starting at the leg's lead contact: (ankle position along the stride as a
# fraction of the step, lift as a fraction of the leg length, foot rotation key).
_WALK_PHASES = (
    (0.5, 0.0, "heel"),       # 0 lead contact
    (1 / 6, 0.0, "flat"),     # 1 stance (down)
    (-1 / 6, 0.0, "flat"),    # 2 stance (passing)
    (-0.5, 0.0, "toe"),       # 3 trailing contact: pushing off the toe
    (-0.3, 0.12, "lift"),     # 4 lift-off behind the body
    (0.12, 0.18, "pass"),     # 5 passing under the body
)


@functools.lru_cache(maxsize=None)
def _leg_rig(drawing: str) -> dict | None:
    """The legs of a side-view biped drawing: per side (``n`` near, ``f`` far) the hip in forward / down
    coordinates relative to the root, thigh and shin lengths and the foot's outline relative to the
    ankle; the rest pose's hip height above the foot line (``h0``). None for drawings without two legs."""
    from .drafts import _DRAWINGS

    fig = _DRAWINGS[drawing]()
    J = fig.joints
    need = ("root",) + tuple(f"{b}_{s}" for s in "nf" for b in ("thigh", "shin", "foot"))
    if not all(b in J for b in need):
        return None
    fwd = fig.facing
    root = np.array(J["root"][1], float)
    legs, floor = {}, -math.inf
    for s in "nf":
        hip = np.array(J[f"thigh_{s}"][1], float)
        knee = np.array(J[f"thigh_{s}"][2], float)
        ankle = np.array(J[f"shin_{s}"][2], float)
        pts = _bone_outline(fig, f"foot_{s}") - ankle
        floor = max(floor, float((pts[:, 1] + ankle[1]).max()))
        legs[s] = {"hip": (fwd * (hip[0] - root[0]), hip[1] - root[1]), "L1": float(np.linalg.norm(knee - hip)),
                   "L2": float(np.linalg.norm(ankle - knee)), "foot": pts}
    return {"fwd": fwd, "legs": legs, "h0": floor - float(root[1])}


def _bone_outline(fig, bone: str) -> np.ndarray:
    """Points on the outline of every shape riding `bone` (design pixels, screen coordinates)."""
    pts = []
    ang = np.linspace(0, 2 * math.pi, 24, endpoint=False)
    for p in fig.prims:
        if p.bone != bone:
            continue
        if p.kind == "poly":
            pts.extend(p.geom)
        elif p.kind == "cap":
            x0, y0, x1, y1, r0, r1 = p.geom
            for (x, y, r) in ((x0, y0, r0), (x1, y1, r1)):
                pts.extend(zip(x + r * np.cos(ang), y + r * np.sin(ang)))
        else:
            cx, cy, rx, ry = p.geom
            c, s = math.cos(p.rot), math.sin(p.rot)
            u, v = rx * np.cos(ang), ry * np.sin(ang)
            pts.extend(zip(cx + c * u - s * v, cy + s * u + c * v))
    return np.array(pts, float).reshape(-1, 2)


def _foot_low(leg: dict, fwd: int, rot: float) -> float:
    """How far below the ankle the foot reaches when rotated by `rot` (pose ``rot`` degrees)."""
    A = _rotm(fwd * rot)
    return float((leg["foot"] @ A.T)[:, 1].max())


def _leg_ik(leg: dict, hip, target) -> tuple[float, float]:
    """(thigh, shin) directions (pose ``dir`` degrees) that put the ankle on `target` (forward / down
    coordinates), the knee bending forward; a target out of reach straightens the leg toward it."""
    hu, hv = hip
    tu, tv = target
    L1, L2 = leg["L1"], leg["L2"]
    D = math.hypot(tu - hu, tv - hv)
    D = min(max(D, abs(L1 - L2) + 1e-3), (L1 + L2) * 0.9995)
    base = math.degrees(math.atan2(tu - hu, tv - hv))
    alpha = math.degrees(math.acos(max(-1.0, min(1.0, (L1 * L1 + D * D - L2 * L2) / (2 * L1 * D)))))
    d1 = base + alpha
    ku, kv = hu + L1 * math.sin(math.radians(d1)), hv + L1 * math.cos(math.radians(d1))
    d2 = math.degrees(math.atan2(tu - ku, tv - kv))
    return d1, d2


def _biped_walk(drawing: str, step: float = 0.95, align: float = 0.75, lift: float = 1.0, drop: float = 0.045,
                feet=None, arm_amp=7.0, cape=(3, 6, 2), plume=(0, 5, 2), rigid_off_arm=False, arm_o_amp=0.5,
                swing_weapon_arm=True, torso_dip=0) -> list[dict]:
    """The six walk keys of a biped drawing (see the section comment above).

    `step` is the distance between the ankles at contact as a fraction of the near leg's length,
    `align` how far the walk brings the two hips under the body (0: the drawing's 3/4 stance, 1: one
    hip line, as seen exactly side-on), `lift` scales the swing foot's height, `drop` is how far the body
    sinks onto the bent lead leg in the down key (fraction of the leg), `feet` the foot rotations per
    phase, `torso_dip` an extra px the upper body and the weapon arm settle in the down key (a heavy mech
    whose cannon arm does not swing: `swing_weapon_arm` False)."""
    rig = _leg_rig(drawing)
    feet = {"heel": -8.0, "flat": 0.0, "toe": 14.0, "lift": 30.0, "pass": 8.0, **(feet or {})}
    fwd, legs = rig["fwd"], rig["legs"]
    L = legs["n"]["L1"] + legs["n"]["L2"]
    d = step * L
    hips = {s: (legs[s]["hip"][0] * (1 - align), legs[s]["hip"][1]) for s in "nf"}

    def reach(s, phase, ext):
        """The highest hip (above the foot line) at which leg `s` still plants its foot for `phase`."""
        u, _, fk = _WALK_PHASES[phase]
        leg = legs[s]
        du = u * d - hips[s][0]
        span = (leg["L1"] + leg["L2"]) * ext
        return math.sqrt(max(span * span - du * du, 0.0)) + hips[s][1] + _foot_low(leg, fwd, feet[fk])

    h_contact = min(reach(s, ph, 0.985) for s in "nf" for ph in (0, 3))
    # the support knee stays soft at passing: the body rises a little over a pixel above the contact,
    # never a bounce (about 2-3% of the figure's height from the down key to the passing key)
    h_pass = min(min(reach(s, 2, 0.995) for s in "nf"), rig["h0"] + 1.0, h_contact + max(1.0, 0.06 * L))
    h_down = min(h_contact, h_pass) - max(1.0, drop * L)
    height = (h_contact, h_down, h_pass)

    keys = []
    for k in range(6):
        h = height[k % 3]
        dirs, rots, ik = {}, {}, {}
        for s, phase in (("n", k), ("f", (k + 3) % 6)):
            u, up, fk = _WALK_PHASES[phase]
            leg = legs[s]
            rot = feet[fk]
            ankle = (u * d, h - up * lift * L - _foot_low(leg, fwd, rot))
            dirs[f"thigh_{s}"], dirs[f"shin_{s}"] = _leg_ik(leg, hips[s], ankle)
            rots[f"foot_{s}"] = rot
            ik[s] = (hips[s], ankle)
        side = 1 if k < 3 else -1
        swing = (-arm_amp, -arm_amp * 0.6, 0.0)[k % 3] * side
        rots.update({"cape": cape[k % 3], "plume": plume[k % 3]})
        if swing_weapon_arm:
            rots["arm_w"] = swing
        if not rigid_off_arm:   # a shield with a painted device only slides: rotating it breaks the device
            rots["arm_o"] = -swing * arm_o_amp
        off = {f"thigh_{s}": (hips[s][0] - legs[s]["hip"][0], 0.0) for s in "nf"}
        off["arm_o"] = (round(-swing / max(arm_amp, 1)), 0)
        if torso_dip and k % 3 == 1:
            off["torso"] = (0, torso_dip)
            if not swing_weapon_arm:
                off["arm_w"] = (0, torso_dip)
        key = _P(dir=dirs, rot=rots, off=off)
        key["ik"] = ik                       # the leg targets, so a master's own feet can be re-planted
        if k % 3 == 0:
            key["plant"] = ("foot_n", "foot_f")   # a contact: both feet on the foot line (pose_master)
        keys.append(key)
    return keys


def _humanoid_poses(drawing: str) -> dict[str, dict]:
    knight = drawing == "knight"
    walk = _biped_walk(drawing, arm_amp=4.0 if knight else 8.0, rigid_off_arm=knight)
    poses = {f"walk_{i}": p for i, p in enumerate(walk)}
    poses["idle"] = _P()
    # breathe: the upper body settles 1px onto the hips, the cape and plume trail it
    poses["idle_1"] = _P(off={"torso": (0, 1)}, rot={"cape": 1, "plume": 2})
    # the wanderer's hand rests on a staff as tall as the figure: rotating that arm re-samples the whole staff
    # and opens and closes the gap between staff and robe (black outline pixels flickering), so it stays rigid
    idle_arm = {} if drawing == "humanoid" else {"arm_w": -2}
    poses["idle_2"] = _P(off={"torso": (0, 1)}, rot={"cape": 2, "plume": 4, **idle_arm})
    poses["idle_3"] = _P(rot={"cape": 1, "plume": 2})
    # attack: anticipation (weapon drawn back), strike (weapon swung through), recovery (back to guard)
    if drawing == "knight":
        poses["windup"] = _biped((((30, 6), (-22, -18)), 0, 0), dir={"arm_w": -166, "weapon": -84},
                                 rot={"cape": -3, "plume": 4}, off={"torso": (-1, 0), "arm_o": (1, 0)})
        poses["attack"] = _biped((((38, 12), (-34, -30)), 0, 10), dir={"arm_w": 62, "weapon": 22},
                                 rot={"cape": 8, "plume": -4}, off={"torso": (2, 1), "arm_o": (-1, 0)},
                                 front=("weapon",))
        poses["recover"] = _biped((((30, 10), (-24, -22)), 0, 4), dir={"arm_w": 36, "weapon": 168},
                                  rot={"cape": 4, "plume": -2}, off={"torso": (1, 0)})
    elif drawing == "adventurer":
        poses["windup"] = _biped((((28, 6), (-22, -18)), 0, 0), dir={"arm_w": 150, "weapon": -106},
                                 rot={"arm_o": 10}, off={"torso": (-1, 0)})
        poses["attack"] = _biped((((38, 12), (-34, -30)), 0, 10), dir={"arm_w": 76, "weapon": 40},
                                 rot={"arm_o": -14}, off={"torso": (2, 1)}, front=("weapon", "arm_w"))
        poses["recover"] = _biped((((30, 10), (-24, -22)), 0, 4), dir={"arm_w": 30, "weapon": 96},
                                  rot={"arm_o": -6}, off={"torso": (1, 0)}, front=("weapon", "arm_w"))
    else:  # the wanderer swings the staff
        poses["windup"] = _biped((((28, 6), (-22, -18)), 0, 0), dir={"arm_w": 20, "weapon": -175},
                                 rot={"cape": -3}, off={"torso": (-1, 0), "arm_w": (-3, -3)})
        poses["attack"] = _biped((((38, 12), (-34, -30)), 0, 10), dir={"arm_w": 56, "weapon": 156},
                                 rot={"cape": 8}, off={"torso": (2, 1)}, front=("weapon", "arm_w"))
        poses["recover"] = _biped((((30, 10), (-24, -22)), 0, 4), dir={"arm_w": 44, "weapon": 166},
                                  rot={"cape": 4}, off={"torso": (1, 0)})
    # the knight's blade already reaches the canvas corner: it rides the jump unrotated
    jump_arm = 0 if drawing == "knight" else -10
    poses["jump"] = _biped((((62, -6), (24, -48)), 0, 20),
                           rot={"arm_w": jump_arm, "arm_o": 0 if knight else 12, "cape": 16, "plume": 10},
                           off={"arm_o": (1, -1)} if knight else None, ground=False)
    poses["hurt"] = _biped((((14, 2), (-8, -6)), -6, 6),
                           rot={"arm_w": {"adventurer": 8, "knight": 0}.get(drawing, 20), "arm_o": 0 if knight else 14,
                                "cape": -12, "plume": -10},
                           off={"torso": (-1 if knight else -2, 0), "arm_o": (-1, -1) if knight else (0, 0)})
    poses["run"] = _biped((((44, 20), (-36, -70)), -10, 30),
                          rot={"arm_w": 0 if knight else -24, "arm_o": 0 if knight else 18, "cape": 14, "plume": 8},
                          off={"torso": (2, 0)})
    return poses


# Quadruped gallop: each leg runs one 6-phase cycle (reach, contact, under, push, lift, swing);
# front legs (upper, lower) bend at the elbow, hind legs at the hock.
_FRONT_CYCLE = ((48, 64), (24, 10), (2, -4), (-26, -20), (-40, -70), (8, -54))
_HIND_CYCLE = ((40, 20), (20, 2), (0, -12), (-30, -36), (-46, -48), (12, 34))


def _quad_pose(f: int, head=(0, 0), tail=0, body=(0, 0), stride=1.0) -> dict:
    d = {}
    for leg, cyc, ph in (("fn", _FRONT_CYCLE, 0), ("ff", _FRONT_CYCLE, 1), ("hn", _HIND_CYCLE, 3), ("hf", _HIND_CYCLE, 4)):
        u, lo = cyc[(f + ph) % 6]
        d[f"upper_{leg}"], d[f"lower_{leg}"] = u * stride, lo * stride
    rot = {f"paw_{leg}": 0.0 for leg in ("fn", "ff", "hn", "hf")}
    rot["tail"] = tail
    return _P(dir=d, rot=rot, off={"head": head, "torso": body})


def _quadruped_poses() -> dict[str, dict]:
    heads = ((0, 0), (0, 1), (0, 2), (0, 1), (0, 0), (0, -1))
    tails = (-8, -3, 4, 10, 6, -2)
    bodies = ((0, 0), (0, 1), (0, 1), (0, 0), (0, -1), (0, -1))
    poses = {f"run_{i}": _quad_pose(i, head=heads[i], tail=tails[i], body=bodies[i]) for i in range(6)}
    poses["idle"] = _P()
    poses["idle_1"] = _P(off={"torso": (0, 1), "head": (0, 1)}, rot={"tail": 4})
    poses["idle_2"] = _P(off={"torso": (0, 1), "head": (0, 1)}, rot={"tail": 8})
    poses["idle_3"] = _P(rot={"tail": 4})
    poses["jump"] = _P(dir={"upper_fn": 70, "lower_fn": 30, "upper_ff": 60, "lower_ff": 20,
                            "upper_hn": -50, "lower_hn": -64, "upper_hf": -44, "lower_hf": -58},
                       rot={"tail": -10}, ground=False)
    poses["windup"] = _P(dir={"upper_fn": -10, "lower_fn": -16, "upper_ff": -16, "lower_ff": -20,
                              "upper_hn": 18, "lower_hn": 24, "upper_hf": 12, "lower_hf": 18},
                         rot={"tail": 6}, off={"head": (-2, 2), "torso": (-1, 1)})
    poses["attack"] = _P(dir={"upper_fn": 34, "lower_fn": 20, "upper_ff": 24, "lower_ff": 12,
                              "upper_hn": -30, "lower_hn": -36, "upper_hf": -24, "lower_hf": -30},
                         rot={"tail": -10}, off={"head": (0, 2), "torso": (1, 0)})
    poses["recover"] = _P(dir={"upper_fn": 14, "lower_fn": 6, "upper_hn": -12, "lower_hn": -14},
                          rot={"tail": -4}, off={"head": (0, 1)})
    poses["hurt"] = _P(dir={"upper_fn": -14, "lower_fn": -10, "upper_hn": 14, "lower_hn": 10},
                       rot={"tail": 5}, off={"head": (-1, -1)})
    poses["run"] = poses["run_0"]
    return poses


# Blob: (sx, sy, lean, lift)
_BLOB_DEFORM = {
    "idle": (1.0, 1.0, 0.0, 0), "idle_1": (1.03, 0.97, 0.0, 0), "idle_2": (1.05, 0.94, 0.0, 0),
    "idle_3": (1.02, 0.98, 0.0, 0),
    "walk_0": (1.0, 1.0, 0.0, 0), "walk_1": (1.1, 0.88, -0.06, 0), "walk_2": (1.14, 0.84, -0.02, 0),
    "walk_3": (0.94, 1.0, 0.1, 0), "walk_4": (0.97, 1.0, 0.06, 0), "walk_5": (1.03, 0.96, 0.02, 0),
    "hop_0": (1.16, 0.8, 0.0, 0), "hop_1": (0.84, 1.0, 0.04, 2), "hop_2": (0.88, 0.98, 0.02, 3),
    "hop_3": (0.96, 0.96, 0.0, 3), "hop_4": (0.88, 1.0, -0.02, 2), "hop_5": (1.2, 0.78, 0.0, 0),
    "hurt": (0.86, 0.94, -0.1, 0), "windup": (1.12, 0.86, -0.08, 0), "attack": (0.84, 1.0, 0.16, 0),
    "recover": (1.04, 0.96, 0.04, 0), "jump": (0.86, 1.0, 0.0, 2),
}


def _blob_poses() -> dict[str, dict]:
    poses = {k: _P(deform=v, ground=(v[3] == 0)) for k, v in _BLOB_DEFORM.items()}
    poses["run"] = poses["walk_3"]
    return poses


def _idle4(**extra) -> dict[str, dict]:
    """A breathing idle: the upper body settles 1px and the secondary parts trail it."""
    out = {"idle": _P()}
    for k, (off, rot) in enumerate(extra.get("keys") or ()):
        out[f"idle_{k + 1}"] = _P(off=off, rot=rot)
    return out


# Top-down walk toward the camera: (left leg dy, right leg dy, left arm dy, right arm dy, body dy). Frames 0
# and 3 are contacts (both feet on the floor row, arms at the end of their swing); in between one foot lifts
# and passes while the planted one stays on the floor row; the body sinks after each contact and rises as
# the foot passes.
_TD_WALK = ((0, 0, -1, 1, 0), (0, -2, -1, 1, 1), (0, -3, 0, 0, -1),
            (0, 0, 1, -1, 0), (-2, 0, 1, -1, 1), (-3, 0, 0, 0, -1))


def _topdown_poses() -> dict[str, dict]:
    poses = _idle4(keys=(({"torso": (0, 1)}, {}), ({"torso": (0, 1), "head": (0, 0)}, {}), ({}, {})))
    for i, (ll, lr, al, ar, body) in enumerate(_TD_WALK):
        poses[f"walk_{i}"] = _P(off={"leg_l": (0, ll), "leg_r": (0, lr), "arm_l": (0, al), "arm_r": (0, ar),
                                     "torso": (0, body)})
    poses["windup"] = _P(dir={"weapon": -170}, off={"arm_l": (0, -3), "torso": (0, 1)})
    poses["attack"] = _P(dir={"weapon": 70}, off={"arm_l": (2, 1), "torso": (0, 1), "arm_r": (0, -1)},
                         front=("weapon", "arm_l"))
    poses["recover"] = _P(dir={"weapon": 125}, off={"arm_l": (1, 0)}, front=("weapon", "arm_l"))
    poses["hurt"] = _P(off={"arm_l": (-1, -2), "arm_r": (1, -2), "torso": (0, -1), "head": (0, 0)},
                       rot={"weapon": 20})
    poses["jump"] = _P(off={"leg_l": (0, -2), "leg_r": (0, -2), "arm_l": (0, -2), "arm_r": (0, -2)}, ground=False)
    poses["run"] = _P(off={"leg_l": (0, 0), "leg_r": (0, -4), "arm_l": (0, -2), "arm_r": (0, 2), "torso": (0, 1)})
    return poses


def _mech_poses() -> dict[str, dict]:
    poses = _idle4(keys=(({"torso": (0, 1)}, {"arm_o": 2}), ({"torso": (0, 1), "arm_w": (0, 1)}, {"arm_o": 3}),
                         ({}, {"arm_o": 1})))
    # a heavy stomp: flat feet at contact, a low lift, the hull settling onto the bent leg
    walk = _biped_walk("mech", step=0.75, lift=0.6, feet={"heel": -4.0, "toe": 8.0, "lift": 14.0, "pass": 4.0},
                       arm_amp=5.0, arm_o_amp=1.0, swing_weapon_arm=False, torso_dip=1)
    poses.update({f"walk_{i}": p for i, p in enumerate(walk)})
    poses["windup"] = _biped((((20, 4), (-14, -12)), 0, 0), rot={"arm_w": -12}, off={"torso": (-1, 0)})
    poses["fire"] = _biped((((20, 4), (-14, -12)), 0, 0), off={"torso": (-1, 0), "arm_w": (-3, 0)}, flash="weapon")
    poses["recover"] = _biped((((18, 4), (-14, -12)), 0, 0), rot={"arm_w": -4}, off={"torso": (-1, 0), "arm_w": (-1, 0)})
    poses["hurt"] = _biped((((8, 0), (-6, -4)), 0, 0), rot={"arm_w": 14, "arm_o": 10}, off={"torso": (-2, 0)})
    poses["jump"] = _biped((((40, -10), (10, -40)), 10, 10), rot={"arm_w": -8, "arm_o": 10}, ground=False)
    poses["run"] = _biped((((26, 10), (-22, -36)), 0, 14), rot={"arm_o": 12}, off={"torso": (1, 0)})
    return poses


def _boss_poses() -> dict[str, dict]:
    poses = _idle4(keys=(({"torso": (0, 1), "head": (0, 1)}, {"tail": 3}),
                         ({"torso": (0, 1), "head": (0, 2)}, {"tail": 6, "head": 2}),
                         ({"head": (0, 1)}, {"tail": 3})))
    heads = (4, 6, 7, 6, 4, 3)
    for i in range(6):
        p = _quad_pose(i, tail=(-6, -2, 3, 6, 3, -2)[i], body=((0, 0), (0, 1), (0, 1), (0, 0), (0, -1), (0, -1))[i],
                       stride=0.6)
        p["rot"]["head"] = heads[i]
        poses[f"charge_{i}"] = p
    poses["windup"] = _P(rot={"head": -3, "tail": 3}, off={"head": (-1, 1)},
                         dir={"upper_fn": 10, "lower_fn": 4, "upper_hn": -8, "lower_hn": -10})
    poses["attack"] = _P(rot={"head": 7, "tail": -4}, off={"head": (0, 3)},
                         dir={"upper_fn": 26, "lower_fn": 12, "upper_ff": 18, "lower_ff": 8,
                              "upper_hn": -22, "lower_hn": -26, "upper_hf": -16, "lower_hf": -20})
    poses["recover"] = _P(rot={"head": 3}, off={"head": (0, 1)})
    poses["cast"] = _P(rot={"head": -4, "tail": 3},
                       dir={"upper_fn": 56, "lower_fn": -24, "upper_ff": 46, "lower_ff": -30,
                            "upper_hn": -10, "lower_hn": -6, "upper_hf": -6, "lower_hf": -4})
    poses["hurt"] = _P(rot={"head": -3, "tail": 4}, off={"head": (-2, 1)})
    poses["jump"] = poses["cast"]
    poses["run"] = poses["charge_0"]
    return poses


def _flyer_poses() -> dict[str, dict]:
    def wings(a, body=(0, 0), b=None):
        return _P(rot={"wing_l": a, "wing_r": -(a if b is None else b)}, off={"body": body})

    return {"idle": _P(), "idle_1": wings(26, (0, 1)), "idle_2": wings(0), "idle_3": wings(-18, (0, -1)),
            "flare": wings(30), "attack": wings(52, (0, 2)), "hurt": wings(-26, (1, 1), b=30),
            "windup": wings(34, (0, -1)), "recover": wings(10)}


def _ordered(poses: dict[str, dict]) -> dict[str, dict]:
    """`idle` first, then `idle_1`.., then the rest in definition order."""
    head = ["idle"] + sorted((k for k in poses if k.startswith("idle_")), key=lambda k: int(k.split("_")[1]))
    return {k: poses[k] for k in head if k in poses} | {k: v for k, v in poses.items() if k not in head}


@functools.lru_cache(maxsize=None)
def _poses_of(drawing: str) -> dict[str, dict]:
    if drawing in ("knight", "humanoid", "adventurer"):
        return _ordered(_humanoid_poses(drawing))
    if drawing == "quadruped":
        return _ordered(_quadruped_poses())
    if drawing == "slime":
        return _ordered(_blob_poses())
    if drawing == "topdown":
        return _ordered(_topdown_poses())
    if drawing == "mech":
        return _ordered(_mech_poses())
    if drawing == "boss":
        return _ordered(_boss_poses())
    if drawing == "flyer":
        return _ordered(_flyer_poses())
    return {"idle": _P()}


def drawing_poses(drawing: str) -> dict[str, dict]:
    """``{pose name: pose}`` for a blockout drawing (a copy)."""
    return copy.deepcopy(_poses_of(drawing))


def pose_names(archetype: str) -> list[str]:
    """Pose names `mode8 draft --pose` accepts for `archetype` (``idle`` is the rest drawing)."""
    from .drafts import ARCHETYPES, _TABLE

    if archetype not in ARCHETYPES:
        raise InputError(f"unknown archetype '{archetype}'; choose from {', '.join(ARCHETYPES)}", param="archetype")
    return list(_poses_of(_TABLE[archetype][0]))


# ---------------------------------------------------------------------------------------------
# Posing the vector blockout
# ---------------------------------------------------------------------------------------------


def _rotm(deg: float) -> np.ndarray:
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s], [s, c]])   # clockwise on screen (y down) for positive angles


def _joint_order(joints: dict) -> list[str]:
    order, seen = [], set()

    def visit(b):
        if b in seen:
            return
        parent = joints[b][0]
        if parent is not None:
            visit(parent)
        seen.add(b)
        order.append(b)

    for b in joints:
        visit(b)
    return order


def bone_transforms(fig, pose: dict) -> dict[str, tuple[np.ndarray, np.ndarray, float]]:
    """World transform of every bone in design coordinates: ``{bone: (A, t, degrees)}`` with
    ``posed = A @ rest + t`` (A a rotation)."""
    fwd = fig.facing
    out: dict[str, tuple[np.ndarray, np.ndarray, float]] = {}
    for b in _joint_order(fig.joints):
        parent, piv, tip = fig.joints[b]
        piv = np.array(piv, float)
        if b in pose["dir"] and tip is not None:
            rest = math.degrees(math.atan2(fwd * (tip[0] - piv[0]), tip[1] - piv[1]))
            delta = (pose["dir"][b] - rest + 180.0) % 360.0 - 180.0
            phi = -fwd * delta
        elif b in pose["rot"]:
            phi = fwd * pose["rot"][b]
        else:
            phi = out[parent][2] if parent is not None else 0.0
        dx, dy = pose["off"].get(b, (0, 0))
        off = np.array([fwd * dx, dy], float)
        if parent is not None:
            A0, t0, _ = out[parent]
            pw = A0 @ piv + t0 + off
        else:
            pw = piv + off
        A = _rotm(phi)
        out[b] = (A, pw - A @ piv, phi)
    return out


def _xf(A, t, p):
    q = A @ np.array(p, float) + t
    return (float(q[0]), float(q[1]))


def posed_fig(fig, pose: dict):
    """A copy of blockout `fig` with every shape moved by its bone's pose transform."""
    from .drafts import _Fig

    out = _Fig(fig.w, fig.h, fig.ground, fig.facing)
    out.g = fig.g
    out.merged = dict(fig.merged)
    out.joints = dict(fig.joints)
    T = bone_transforms(fig, pose) if fig.joints else {}
    ident = (np.eye(2), np.zeros(2), 0.0)
    prims = []
    for p in fig.prims:
        q = copy.copy(p)
        A, t, phi = T.get(p.bone or "root", T.get("root", ident))
        if p.kind == "ell":
            cx, cy, rx, ry = p.geom
            q.geom = (*_xf(A, t, (cx, cy)), rx, ry)
            q.rot = p.rot + math.radians(phi)
        elif p.kind == "cap":
            x0, y0, x1, y1, r0, r1 = p.geom
            q.geom = (*_xf(A, t, (x0, y0)), *_xf(A, t, (x1, y1)), r0, r1)
        else:
            q.geom = tuple(_xf(A, t, pt) for pt in p.geom)
        prims.append(q)
    front = set(pose.get("front") or ())
    out.prims = [p for p in prims if p.bone not in front] + [p for p in prims if p.bone in front]
    if pose.get("deform"):
        _deform_fig(out, pose["deform"])
    return out


def clamp_deform(deform, box, W: int, H: int, scale_y: float = 1.0):
    """Fit a blob deformation inside the canvas: `box` = (x0, y0, x1, y1) of the rest body (pixels,
    exclusive ends). A squash or stretch that would cross the 1px border keeps its aspect change
    (width / height ratio) and gives up size instead, so a canvas-tight master still squashes."""
    sx, sy, lean, lift = deform
    bw, bh = max(1, box[2] - box[0]), max(1, box[3] - box[1])
    sx_max = (W - 2) / bw
    sy_max = max(0.1, (box[3] - 1 - lift * scale_y) / bh)
    aspect = sx / sy
    if sx > sx_max:
        sx = sx_max
        sy = sx / aspect
    if sy > sy_max:
        sy = sy_max
        sx = min(sx_max, sy * aspect)
    return (sx, sy, lean, lift)


def _deform_fig(fig, deform) -> None:
    """Squash / stretch / lean a figure in place about its base center (the blob rig)."""
    sx, sy, lean, lift = deform
    gx, gy = fig.w / 2.0, fig.h - 1.0
    k = math.sqrt(sx * sy)

    def P(x, y):
        ny = gy - (gy - y) * sy - lift
        return (gx + (x - gx) * sx + lean * (gy - ny) * fig.facing, ny)

    for p in fig.prims:
        if p.keep:   # eyes, mouth, glints ride along unscaled (the face stays rigid, as on a master)
            if p.kind == "ell":
                c = (p.geom[0], p.geom[1])
            elif p.kind == "cap":
                c = ((p.geom[0] + p.geom[2]) / 2, (p.geom[1] + p.geom[3]) / 2)
            else:
                c = tuple(np.mean(np.array(p.geom, float), axis=0))
            nx, ny = P(*c)
            dx, dy = nx - c[0], ny - c[1]
            if p.kind == "ell":
                p.geom = (p.geom[0] + dx, p.geom[1] + dy, p.geom[2], p.geom[3])
            elif p.kind == "cap":
                x0, y0, x1, y1, r0, r1 = p.geom
                p.geom = (x0 + dx, y0 + dy, x1 + dx, y1 + dy, r0, r1)
            else:
                p.geom = tuple((x + dx, y + dy) for x, y in p.geom)
            continue
        if p.kind == "ell":
            cx, cy, rx, ry = p.geom
            p.geom = (*P(cx, cy), rx * sx, ry * sy)
        elif p.kind == "cap":
            x0, y0, x1, y1, r0, r1 = p.geom
            p.geom = (*P(x0, y0), *P(x1, y1), r0 * k, r1 * k)
        else:
            p.geom = tuple(P(*pt) for pt in p.geom)


def _shifted(fig, dx: float, dy: float, w: float, h: float):
    from .drafts import _Fig

    out = _Fig(w, h, False, fig.facing)
    out.g, out.merged, out.joints = fig.g, dict(fig.merged), dict(fig.joints)
    for p in fig.prims:
        q = copy.copy(p)
        if p.kind == "ell":
            cx, cy, rx, ry = p.geom
            q.geom = (cx + dx, cy + dy, rx, ry)
        elif p.kind == "cap":
            x0, y0, x1, y1, r0, r1 = p.geom
            q.geom = (x0 + dx, y0 + dy, x1 + dx, y1 + dy, r0, r1)
        else:
            q.geom = tuple((x + dx, y + dy) for x, y in p.geom)
        out.prims.append(q)
    return out


def _padded_raster(fig, W: int, H: int):
    """Rasterize `fig` (design size fig.w x fig.h -> W x H) on a canvas padded on every side, so posed
    limbs are never clipped before the frame is placed. Returns (role_idx, tone, names, pad_x, pad_y)."""
    from .drafts import _rasterize

    sx, sy = W / fig.w, H / fig.h
    px, py = max(8, W // 3), max(8, H // 3)
    big = _shifted(fig, px / sx, py / sy, fig.w + 2 * px / sx, fig.h + 2 * py / sy)
    role_idx, tone, names = _rasterize(big, W + 2 * px, H + 2 * py)
    return role_idx, tone, names, px, py


@functools.lru_cache(maxsize=256)
def _render_posed_cached(drawing: str, pose_name: str, W: int, H: int):
    from .drafts import _DRAWINGS, _render_cached

    poses = _poses_of(drawing)
    if pose_name not in poses:
        raise InputError(f"unknown pose '{pose_name}' for this archetype; choose from {', '.join(poses)}", param="pose")
    pose = poses[pose_name]
    if pose_name == "idle" and not pose.get("deform"):
        return _render_cached(drawing, W, H)
    fig = _DRAWINGS[drawing]()
    if pose.get("deform"):
        rr = _render_cached(drawing, W, H)[0] >= 0
        ys, xs = np.nonzero(rr)
        box = (xs.min() * fig.w / W, ys.min() * fig.h / H, (xs.max() + 1) * fig.w / W, (ys.max() + 1) * fig.h / H)
        pose = dict(pose, deform=clamp_deform(pose["deform"], box, fig.w, fig.h))
    rest_role, _, _, _, ry = _padded_raster(fig, W, H)
    role_idx, tone, names, px, py = _padded_raster(posed_fig(fig, pose), W, H)
    rows_rest = np.nonzero((rest_role >= 0).any(axis=1))[0]
    if fig.ground and pose.get("ground", True):
        rows = np.nonzero((role_idx >= 0).any(axis=1))[0]
        top = int(rows[-1]) - (H - 2)
    elif fig.ground:
        top = int(rows_rest[-1]) - (H - 2)
    else:
        top = py
    role_idx = role_idx[top:top + H, px:px + W].copy()
    tone = tone[top:top + H, px:px + W].copy()
    role_idx[0, :] = role_idx[-1, :] = -1
    role_idx[:, 0] = role_idx[:, -1] = -1
    role_idx.setflags(write=False)
    tone.setflags(write=False)
    return role_idx, tone, tuple(names)


def posed_draft_image(archetype: str, pose: str = "idle", palette=None, size=None) -> Image.Image:
    """The blockout of `archetype` in keyframe `pose` (see :func:`pose_names`), re-lit from the top-left,
    colored like :func:`mode8.drafts.make_draft_image`."""
    from .drafts import make_draft_image

    return make_draft_image(archetype, palette, size, pose=pose)


def keyframe_drafts(archetype: str, animation: str | None = None, palette=None, size=None) -> dict[str, Image.Image]:
    """The posed blockout for every frame of `archetype`'s rig animations (or of one `animation`), in
    canonical frame order: the per-key pose guides of keyframe-guided generation."""
    from .anim import RIG_ANIMATIONS
    from .drafts import ARCHETYPE_INFO, ARCHETYPES

    if archetype not in ARCHETYPES:
        raise InputError(f"unknown archetype '{archetype}'; choose from {', '.join(ARCHETYPES)}", param="archetype")
    rig = ARCHETYPE_INFO[archetype]["rig"]
    anims = RIG_ANIMATIONS.get(rig or "", {})
    if animation is not None and animation not in anims:
        raise InputError(f"unknown animation '{animation}' for {archetype}; choose from {', '.join(anims) or 'none'}",
                         param="animation")
    names = pose_names(archetype)
    out: dict[str, Image.Image] = {}
    for aname, anim in anims.items():
        if animation is not None and aname != animation:
            continue
        for f in anim["frames"]:
            if f in names and f not in out:
                out[f] = posed_draft_image(archetype, f, palette, size)
    return out


# ---------------------------------------------------------------------------------------------
# Pixel-art rotation (RotSprite)
# ---------------------------------------------------------------------------------------------


def _scale2x(k: np.ndarray) -> np.ndarray:
    p = np.pad(k, 1, constant_values=-1)
    B, D, F, Hh, E = p[:-2, 1:-1], p[1:-1, :-2], p[1:-1, 2:], p[2:, 1:-1], k
    out = np.empty((k.shape[0] * 2, k.shape[1] * 2), k.dtype)
    out[0::2, 0::2] = np.where((D == B) & (B != F) & (D != Hh), D, E)
    out[0::2, 1::2] = np.where((B == F) & (B != D) & (F != Hh), F, E)
    out[1::2, 0::2] = np.where((D == Hh) & (D != B) & (Hh != F), D, E)
    out[1::2, 1::2] = np.where((Hh == F) & (D != Hh) & (B != F), F, E)
    return out


def _keys(rgba: np.ndarray) -> np.ndarray:
    k = (rgba[..., 0].astype(np.int64) << 16) | (rgba[..., 1].astype(np.int64) << 8) | rgba[..., 2]
    return np.where(rgba[..., 3] >= 128, k, -1)


def _unkeys(k: np.ndarray) -> np.ndarray:
    out = np.zeros(k.shape + (4,), np.uint8)
    on = k >= 0
    out[..., 0] = np.where(on, (k >> 16) & 255, 0)
    out[..., 1] = np.where(on, (k >> 8) & 255, 0)
    out[..., 2] = np.where(on, k & 255, 0)
    out[..., 3] = np.where(on, 255, 0)
    return out


@dataclass
class _Layer:
    bone: str
    keys: np.ndarray                   # (H, W) int64 color keys, -1 empty: visible + inpainted pixels
    visible: np.ndarray                # (H, W) bool: the pixels the master shows for this layer
    box: tuple[int, int, int, int] | None = None
    up8: np.ndarray | None = field(default=None, repr=False)

    def prepare(self):
        on = self.keys >= 0
        if not on.any():
            self.box = None
            return
        ys, xs = np.nonzero(on)
        m = 2
        H, W = self.keys.shape
        x0, x1 = max(0, xs.min() - m), min(W, xs.max() + 1 + m)
        y0, y1 = max(0, ys.min() - m), min(H, ys.max() + 1 + m)
        self.box = (int(x0), int(y0), int(x1), int(y1))
        up = self.keys[y0:y1, x0:x1]
        for _ in range(3):
            up = _scale2x(up)
        self.up8 = up


def _transform_layer(layer: _Layer, A: np.ndarray, t: np.ndarray, W: int, H: int, pad: int = 0) -> np.ndarray:
    """The layer's pixels moved by ``q = A p + t`` (master pixel space) into a (H, W) key image whose
    origin sits `pad` pixels up-left of the master's."""
    t = np.asarray(t, float) + pad
    out = np.full((H, W), -1, np.int64)
    if layer.box is None:
        return out
    x0, y0, x1, y1 = layer.box
    if np.allclose(A, np.eye(2), atol=1e-6):
        d = np.round(t).astype(int)
        src = layer.keys[y0:y1, x0:x1]
        dx0, dy0 = x0 + d[0], y0 + d[1]
        sx0, sy0 = max(0, -dx0), max(0, -dy0)
        ex, ey = min(src.shape[1], W - dx0), min(src.shape[0], H - dy0)
        if ex > sx0 and ey > sy0:
            region = src[sy0:ey, sx0:ex]
            tgt = out[dy0 + sy0:dy0 + ey, dx0 + sx0:dx0 + ex]
            np.copyto(tgt, region, where=region >= 0)
        return out
    corners = np.array([[x0, y0], [x1, y0], [x0, y1], [x1, y1]], float)
    q = corners @ A.T + t
    qx0, qy0 = np.floor(q.min(0)).astype(int) - 1
    qx1, qy1 = np.ceil(q.max(0)).astype(int) + 1
    qx0, qy0, qx1, qy1 = max(0, qx0), max(0, qy0), min(W, qx1), min(H, qy1)
    if qx1 <= qx0 or qy1 <= qy0:
        return out
    gx, gy = np.meshgrid(np.arange(qx0, qx1) + 0.5, np.arange(qy0, qy1) + 0.5)
    inv = np.linalg.inv(A)
    px = inv[0, 0] * (gx - t[0]) + inv[0, 1] * (gy - t[1])
    py = inv[1, 0] * (gx - t[0]) + inv[1, 1] * (gy - t[1])
    ux = np.floor((px - x0) * 8).astype(int)
    uy = np.floor((py - y0) * 8).astype(int)
    up = layer.up8
    ok = (ux >= 0) & (uy >= 0) & (ux < up.shape[1]) & (uy < up.shape[0])
    vals = np.full(gx.shape, -1, np.int64)
    vals[ok] = up[uy[ok], ux[ok]]
    out[qy0:qy1, qx0:qx1] = vals
    return out


# ---------------------------------------------------------------------------------------------
# Fitting a master to a blockout
# ---------------------------------------------------------------------------------------------

RIG_DRAWINGS: dict[str, tuple[str, ...]] = {
    "humanoid": ("knight", "humanoid", "adventurer"),
    "quadruped": ("quadruped",),
    "boss_quadruped": ("boss",),
    "flyer": ("flyer",),
    "topdown": ("topdown",),
    "mech": ("mech",),
    "blob": ("slime",),
}

_FOOT_BONES = ("foot_n", "foot_f", "shin_n", "shin_f", "paw_fn", "paw_ff", "paw_hn", "paw_hf",
               "lower_fn", "lower_ff", "lower_hn", "lower_hf", "foot_l", "foot_r", "leg_l", "leg_r")


def _prim_fields(fig, W: int, H: int, S, O):
    """Per-prim masks and normals on the master grid for design->master transform q = S p + O."""
    sx, sy = S
    X, Y = np.meshgrid(np.arange(W) + 0.5 - O[0], np.arange(H) + 0.5 - O[1])
    out = []
    for p in fig.prims:
        m, n = p.eval(X, Y, sx, sy)
        out.append((m, n))
    return out


def _nearest_fill(labels: np.ndarray, target: np.ndarray) -> np.ndarray:
    """Give every `target` pixel with label < 0 the label of its nearest labelled pixel (8-way BFS)."""
    lab = labels.copy()
    H, W = lab.shape
    for _ in range(H + W):
        todo = target & (lab < 0)
        if not todo.any():
            break
        grown = lab.copy()
        pad = np.pad(lab, 1, constant_values=-1)
        for dy, dx in ((0, -1), (0, 1), (-1, 0), (1, 0), (-1, -1), (-1, 1), (1, -1), (1, 1)):
            nb = pad[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
            take = todo & (grown < 0) & (nb >= 0)
            grown[take] = nb[take]
        if (grown == lab).all():
            break
        lab = grown
    return lab


@dataclass
class MasterFit:
    drawing: str
    flipped: bool             # the master faces away from the drawing's canonical facing
    iou: float
    mode: str                 # "canvas" | "bbox"
    S: tuple[float, float]
    O: tuple[float, float]


def _silhouette(drawing: str, W: int, H: int, S, O):
    from .drafts import _DRAWINGS

    fig = _DRAWINGS[drawing]()
    fields = _prim_fields(fig, W, H, S, O)
    cover = np.zeros((H, W), bool)
    for m, _ in fields:
        cover |= m
    return fig, fields, cover


def _ground_offset(fig, cover: np.ndarray, H: int) -> int:
    rows = np.nonzero(cover[:H - 1].any(axis=1))[0]
    if not fig.ground or not len(rows):
        return 0
    return max(0, (H - 2) - int(rows[-1]))


def _iou(a: np.ndarray, b: np.ndarray) -> float:
    u = (a | b).sum()
    return float((a & b).sum()) / float(u) if u else 0.0


def fit_master(core: Image.Image, rig: str, archetype: str | None = None, facing: str | None = None) -> MasterFit:
    """Find the blockout (and placement) that best matches the outline-stripped master `core`."""
    from .drafts import _DRAWINGS, _TABLE

    W, H = core.size
    mask = np.asarray(core)[..., 3] >= 128
    if archetype is not None:
        drawings = [_TABLE[archetype][0]]
    else:
        drawings = list(RIG_DRAWINGS.get(rig, ()))
    best = None
    for drawing in drawings:
        fig = _DRAWINGS[drawing]()
        canon = "right" if fig.facing > 0 else "left"
        if archetype is not None:
            flips = [bool(_TABLE[archetype][1])]
        elif facing is not None and _has_facing(drawing):
            flips = [facing != canon]
        else:
            flips = [False, True] if _has_facing(drawing) else [False]
        for flip in flips:
            m = mask[:, ::-1] if flip else mask
            for mode in ("canvas", "bbox"):
                S = (W / fig.w, H / fig.h)
                O = (0.0, 0.0)
                _, _, cover = _silhouette(drawing, W, H, S, O)
                O = (0.0, float(_ground_offset(fig, cover, H)))
                if mode == "bbox":
                    if not m.any():
                        continue
                    _, _, cover = _silhouette(drawing, W, H, S, O)
                    if not cover.any():
                        continue
                    ys, xs = np.nonzero(cover)
                    ms, mx = np.nonzero(m)
                    kx = (mx.max() - mx.min() + 1) / (xs.max() - xs.min() + 1)
                    ky = (ms.max() - ms.min() + 1) / (ys.max() - ys.min() + 1)
                    S2 = (S[0] * kx, S[1] * ky)
                    # place so the bounding boxes coincide
                    bx0 = (xs.min() - O[0]) / S[0]
                    by0 = (ys.min() - O[1]) / S[1]
                    S, O = S2, (float(mx.min() - bx0 * S2[0]), float(ms.min() - by0 * S2[1]))
                _, _, cover = _silhouette(drawing, W, H, S, O)
                cand = MasterFit(drawing, flip, round(_iou(cover, m), 4), mode, S, O)
                if best is None or cand.iou > best.iou + 1e-9:
                    best = cand
    if best is None:
        raise InputError(f"rig '{rig}' has no blockout to fit", param="rig")
    return best


def _has_facing(drawing: str) -> bool:
    from .drafts import _DRAWINGS

    return bool(_DRAWINGS[drawing]().joints) and drawing not in ("slime", "flyer", "topdown", "starfighter")


# ---------------------------------------------------------------------------------------------
# Rigging a master: per-bone layers with inpainted hidden areas
# ---------------------------------------------------------------------------------------------

_T_SHADOW, _T_LIGHT = 0.38, 0.80


@dataclass
class MasterRig:
    fit: MasterFit
    fig: object
    core: np.ndarray            # (H, W, 4) canonical-facing, outline stripped
    layers: list[_Layer]
    label: np.ndarray           # (H, W) layer index per opaque core pixel, -1 transparent
    size: tuple[int, int]
    features: np.ndarray | None = None   # blob: rigid face pixels
    warnings: list[str] = field(default_factory=list)


def rig_master(core_img: Image.Image, rig: str, archetype: str | None = None, facing: str | None = None) -> MasterRig:
    """Split an outline-stripped master into bone layers fitted to the rig's best blockout."""
    from .drafts import _LIGHT, SPECULAR_ROLES

    fit = fit_master(core_img, rig, archetype, facing)
    core = np.asarray(core_img).copy()
    if fit.flipped:
        core = core[:, ::-1].copy()
    H, W = core.shape[:2]
    fig, fields, cover = _silhouette(fit.drawing, W, H, fit.S, fit.O)
    solid = core[..., 3] >= 128

    # layers: contiguous runs of shapes on one bone, in drawing order (back to front)
    layer_of_prim: list[int] = []
    bones: list[str] = []
    for p in fig.prims:
        b = p.bone or "root"
        if not bones or bones[-1] != b:
            bones.append(b)
        layer_of_prim.append(len(bones) - 1)
    n = len(bones)
    front = np.full((H, W), -1, int)       # front-most layer of the blockout
    lt = np.full((n, H, W), -1, int)        # each layer's own tone (front-most shape within it)
    lr = np.full((n, H, W), -1, int)        # ... and its material role
    roles = sorted({p.role for p in fig.prims})
    for i, (m, nrm) in enumerate(fields):
        li = layer_of_prim[i]
        front[m] = li
        p = fig.prims[i]
        v = nrm @ _LIGHT
        tone = np.where(v >= _T_LIGHT, 3, np.where(v >= _T_SHADOW, 2, 1))
        if p.role in SPECULAR_ROLES:
            tone = np.where(v >= 0.965, 4, tone)
        tone = np.clip(tone + p.bias, 0, 4)
        lt[li][m] = tone[m]
        lr[li][m] = roles.index(p.role)
    label = np.where(solid, front, -1)
    label = _nearest_fill(label, solid)
    label[~solid] = -1

    keys = _keys(core)
    layers: list[_Layer] = []
    for li, b in enumerate(bones):
        vis = label == li
        lk = np.where(vis, keys, -1)
        # hidden pixels: this layer's solid exists there, the master shows a layer in front of it
        hidden = (lt[li] >= 0) & solid & (label > li)
        if hidden.any():
            # colour each hidden pixel from what the master shows for the same material and tone of
            # this layer (fall back to the layer's other materials when one never shows)
            agree = vis & (front == li) & (lt[li] >= 0)
            src = agree if agree.sum() >= 4 else vis & (lt[li] >= 0)
            fill = np.full((H, W), -1, np.int64)
            for r in np.unique(lr[li][hidden]):
                sel_r = src & (lr[li] == r)
                if sel_r.sum() < 3:
                    sel_r = src
                table = {}
                for t in range(5):
                    sel = sel_r & (lt[li] == t)
                    if sel.any():
                        vals, cnt = np.unique(keys[sel], return_counts=True)
                        table[t] = int(vals[np.argmax(cnt)])
                if not table:
                    continue
                have = np.array(sorted(table))
                for t in range(5):
                    if t not in table:
                        table[t] = table[int(have[np.argmin(np.abs(have - t))])]
                hr = hidden & (lr[li] == r)
                fill[hr] = [table[int(t)] for t in np.clip(lt[li][hr], 0, 4)]
            lk = np.where(hidden & (fill >= 0), fill, lk)
        layer = _Layer(b, lk, vis)
        layer.prepare()
        layers.append(layer)
    return MasterRig(fit, fig, core, layers, label, (W, H))


def _design_to_master(A, t, S, O):
    Sm = np.diag(S)
    Si = np.diag([1.0 / S[0], 1.0 / S[1]])
    Am = Sm @ A @ Si
    tm = Sm @ t + np.array(O) - Am @ np.array(O)
    return Am, tm


def _close_joints(keys: np.ndarray, lab: np.ndarray, moved: np.ndarray) -> None:
    """Fill 1px gaps that rotated parts open at joints (transparent pixels pinched between opaque
    pixels of a moved layer), in place."""
    H, W = keys.shape
    on = keys >= 0
    pad = np.pad(on, 1)
    l, r = pad[1:-1, :-2], pad[1:-1, 2:]
    u, d = pad[:-2, 1:-1], pad[2:, 1:-1]
    gap = ~on & ((l & r) | (u & d))
    near_moved = np.zeros_like(on)
    pm = np.pad(moved, 1)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            near_moved |= pm[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
    gap &= near_moved
    if not gap.any():
        return
    pk = np.pad(keys, 1, constant_values=-1)
    for y, x in zip(*np.nonzero(gap)):
        for dy, dx in ((0, -1), (-1, 0), (0, 1), (1, 0)):
            v = pk[1 + y + dy, 1 + x + dx]
            if v >= 0:
                keys[y, x] = v
                lab[y, x] = -2
                break


def _drop_specks(keys: np.ndarray, moved: np.ndarray) -> None:
    """Remove opaque pixels of moved layers with at most one opaque 8-neighbour (rotation dust)."""
    H, W = keys.shape
    on = keys >= 0
    pad = np.pad(on, 1)
    cnt = sum(pad[1 + dy:1 + dy + H, 1 + dx:1 + dx + W].astype(int)
              for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx)
    keys[on & moved & (cnt <= 1)] = -1


def pose_master(rig: MasterRig, pose: dict, rest_floor: int | None = None) -> tuple[Image.Image, dict]:
    """Render the rigged master in `pose`; returns (RGBA image in the master's facing, info).

    Parts are composited on a padded canvas, so a foot that swings below the frame before the figure is
    re-grounded keeps all of its pixels. ``info``: ``dy`` (the grounding shift), ``bone_px`` (pixels each
    bone drew, hidden ones included), ``label`` (the layer index shown at each pixel, -1 empty, -2 a closed
    joint), ``shift`` (``{layer index: (dx, dy)}`` for layers that only moved by whole pixels) and ``bones``
    (the bone of each layer index).

    A pose that plants several feet (``plant``, a walk contact) puts each of them on the foot line: the
    master's own feet are not the blockout's, so a foot left a pixel or two above the line raises the
    lower foot's leg target by the gap (its knee bends a little more) and the figure is re-grounded."""
    plant = pose.get("plant")
    if not plant or not pose.get("ik") or rest_floor is None or not pose.get("ground", True):
        return _pose_master(rig, pose, rest_floor)
    legs = (_leg_rig(rig.fit.drawing) or {}).get("legs")
    im, info = _pose_master(rig, pose, rest_floor)
    if not legs:
        return im, info
    sy = rig.fit.S[1]
    for _ in range(3):
        rows = {}
        for fb in plant:
            m = np.isin(info["label"], [i for i, b in enumerate(info["bones"]) if b == fb])
            if m.any():
                rows[fb] = int(np.nonzero(m.any(axis=1))[0].max())
        if len(rows) < 2 or len(set(rows.values())) == 1:
            break
        top = min(rows.values())
        pose = dict(pose, dir=dict(pose["dir"]), ik=dict(pose["ik"]))
        for fb, r in rows.items():
            if r > top:   # this foot reaches lower: lift its target by the gap
                s = fb.rsplit("_", 1)[1]
                hip, (u, v) = pose["ik"][s]
                pose["ik"][s] = (hip, (u, v - (r - top) / sy))
                pose["dir"][f"thigh_{s}"], pose["dir"][f"shin_{s}"] = _leg_ik(legs[s], hip, pose["ik"][s][1])
        im, info = _pose_master(rig, pose, rest_floor)
    return im, info


def _pose_master(rig: MasterRig, pose: dict, rest_floor: int | None = None) -> tuple[Image.Image, dict]:
    W, H = rig.size
    if pose.get("deform"):
        return _deform_master(rig, pose)
    T = bone_transforms(rig.fig, pose)
    ident = (np.eye(2), np.zeros(2), 0.0)
    front = set(pose.get("front") or ())
    order = [i for i, L in enumerate(rig.layers) if L.bone not in front] + \
            [i for i, L in enumerate(rig.layers) if L.bone in front]
    P = max(8, max(W, H) // 4)
    PW, PH = W + 2 * P, H + 2 * P
    keys = np.full((PH, PW), -1, np.int64)
    lab = np.full((PH, PW), -1, int)
    moved = np.zeros((PH, PW), bool)
    bone_px: dict[str, int] = {}
    shifts: dict[int, tuple[int, int]] = {}
    for i in order:
        L = rig.layers[i]
        A, t, phi = T.get(L.bone, T.get("root", ident))
        Am, tm = _design_to_master(A, t, rig.fit.S, rig.fit.O)
        if abs(phi) < 0.25:
            Am = np.eye(2)
            shifts[i] = tuple(int(v) for v in np.round(tm))
        lk = _transform_layer(L, Am, tm, PW, PH, pad=P)
        on = lk >= 0
        bone_px[L.bone] = bone_px.get(L.bone, 0) + int(on.sum())
        keys[on] = lk[on]
        lab[on] = i
        if abs(phi) >= 0.25:
            moved |= on
    _close_joints(keys, lab, moved)
    _drop_specks(keys, moved)
    lab[keys < 0] = -1
    if pose.get("flash"):
        _muzzle_flash(rig, T, pose["flash"], keys, pad=P)
    # plant the lowest foot on the master's foot line
    dy = 0
    if pose.get("ground", True) and rig.fig.ground and rest_floor is not None:
        feet = np.isin(lab, [i for i, L in enumerate(rig.layers) if L.bone in _FOOT_BONES])
        rows = np.nonzero((feet if feet.any() else keys >= 0).any(axis=1))[0]
        if len(rows):
            dy = (rest_floor + P) - int(rows[-1])
    top = P - dy
    before = int((keys >= 0).sum())
    keys = keys[top:top + H, P:P + W].copy()
    lab = lab[top:top + H, P:P + W].copy()
    if pose.get("ground", True) and rig.fig.ground and rest_floor is not None:
        keys[rest_floor + 1:] = -1    # a staff or a tail tip never digs below the foot line
    keys[0, :] = keys[-1, :] = -1
    keys[:, 0] = keys[:, -1] = -1
    lab[keys < 0] = -1
    clipped = before - int((keys >= 0).sum())
    rgba = _unkeys(keys)
    # where each translated (unrotated) layer's pixels went, in the output's orientation
    sh = {i: ((-d[0] if rig.fit.flipped else d[0]), d[1] + dy) for i, d in shifts.items()}
    if rig.fit.flipped:
        rgba = rgba[:, ::-1]
        lab = lab[:, ::-1]
    info = {"dy": dy, "bone_px": bone_px, "label": np.ascontiguousarray(lab), "shift": sh,
            "bones": [L.bone for L in rig.layers], "clipped": clipped}
    return Image.fromarray(np.ascontiguousarray(rgba), "RGBA"), info


def _muzzle_flash(rig: MasterRig, T: dict, bone: str, keys: np.ndarray, pad: int = 0) -> None:
    """A 3-pixel flash in the master's brightest color just past the tip of `bone` (a fired cannon)."""
    from .ramps import oklab

    joint = rig.fig.joints.get(bone)
    if joint is None or joint[2] is None or bone not in T:
        return
    A, t, _ = T[bone]
    Am, tm = _design_to_master(A, t, rig.fit.S, rig.fit.O)
    piv = Am @ (np.array(joint[1]) * rig.fit.S + rig.fit.O) + tm + pad
    tip = Am @ (np.array(joint[2]) * rig.fit.S + rig.fit.O) + tm + pad
    d = tip - piv
    d = d / (np.linalg.norm(d) + 1e-9)
    solid = rig.core[..., 3] >= 128
    cols = rig.core[..., :3][solid].astype(float)
    if not len(cols):
        return
    bright = rig.core[..., :3][solid][int(np.argmax(oklab(cols)[:, 0]))]
    key = (int(bright[0]) << 16) | (int(bright[1]) << 8) | int(bright[2])
    H, W = keys.shape
    n = np.array([-d[1], d[0]])
    for k, off in ((1.5, 0), (2.5, 0), (1.5, 1), (1.5, -1)):
        x, y = np.floor(tip + d * k + n * off).astype(int)
        if 1 <= x < W - 1 and 1 <= y < H - 1 and keys[y, x] < 0:
            keys[y, x] = key


_SOLE_BONES = ("foot_n", "foot_f", "paw_fn", "paw_ff", "paw_hn", "paw_hf")


@functools.lru_cache(maxsize=None)
def _sole_outlines(drawing: str) -> tuple:
    from .drafts import _DRAWINGS

    fig = _DRAWINGS[drawing]()
    out = []
    for b in _SOLE_BONES:
        if b in fig.joints:
            pts = _bone_outline(fig, b)
            if len(pts):
                out.append((b, pts, np.array(fig.joints[b][1], float)))
    return fig, tuple(out)


def planted_feet(drawing: str, pose_name: str) -> dict[str, float]:
    """``{foot bone: forward position of its joint (design px)}`` for the feet of `drawing` that touch the
    foot line in pose `pose_name` (within half a pixel of the lowest foot); empty for an airborne or a
    deforming pose and for drawings without feet."""
    pose = _poses_of(drawing).get(pose_name)
    fig, soles = _sole_outlines(drawing)
    if pose is None or not soles or not pose.get("ground", True) or pose.get("deform"):
        return {}
    T = bone_transforms(fig, pose)
    marks = {}
    for b, pts, piv in soles:
        A, t, _ = T[b]
        marks[b] = (float((pts @ A.T + t)[:, 1].max()), fig.facing * float((A @ piv + t)[0]))
    low = max(y for y, _ in marks.values())
    return {b: x for b, (y, x) in marks.items() if y >= low - 0.5}


@functools.lru_cache(maxsize=None)
def walk_stride(drawing: str, frames: tuple[str, ...]) -> float | None:
    """How far (design px) the planted foot travels back per cycle of the looping animation `frames`:
    the distance an engine moves the actor per cycle so the feet never slide (speed = stride * fps /
    ticks per cycle). Measured on the poses: per frame step, the mean backward move of the feet planted on
    both frames; the median step times the frame count. None when no foot is planted throughout (a
    hover, a blob crawl) or the feet do not travel (an idle, a top-down walk toward the camera)."""
    if len(frames) < 2:
        return None
    marks = [planted_feet(drawing, f) for f in frames]
    if not all(marks):
        return None
    steps = []
    for i, a in enumerate(marks):
        b = marks[(i + 1) % len(marks)]
        shared = [a[k] - b[k] for k in a if k in b]
        if shared:
            steps.append(float(np.mean(shared)))
    if not steps:
        return None
    v = float(np.median(steps))
    return v * len(frames) if v > 0.25 else None


def rest_floor(rig: MasterRig) -> int:
    """The master's foot line: the lowest row of its foot layers (all pixels when it has none)."""
    feet = np.isin(rig.label, [i for i, L in enumerate(rig.layers) if L.bone in _FOOT_BONES])
    m = feet if feet.any() else rig.label >= 0
    rows = np.nonzero(m.any(axis=1))[0]
    return int(rows[-1]) if len(rows) else rig.size[1] - 2


# ---------------------------------------------------------------------------------------------
# The blob rig: squash and stretch about the base, rigid face
# ---------------------------------------------------------------------------------------------


def _blob_features(core: np.ndarray) -> np.ndarray:
    """Face pixels of a blob (eyes, mouth, highlights): small components that stand out in value from
    the body around them, grown by one pixel."""
    from .ramps import oklab

    H, W = core.shape[:2]
    solid = core[..., 3] >= 128
    L = np.zeros((H, W))
    L[solid] = oklab(core[..., :3][solid].astype(float))[:, 0]
    # local body value: median of the solid pixels in a 7x7 window
    r = 3
    pad = np.pad(np.where(solid, L, np.nan), r, constant_values=np.nan)
    stack = np.stack([pad[dy:dy + H, dx:dx + W] for dy in range(2 * r + 1) for dx in range(2 * r + 1)])
    with np.errstate(all="ignore"):
        import warnings as _w

        with _w.catch_warnings():
            _w.simplefilter("ignore", RuntimeWarning)
            med = np.nanmedian(stack, axis=0)
    odd = solid & (np.abs(L - np.nan_to_num(med)) > 0.14)
    from .drafts import _components

    lab, n = _components(odd)
    keep = np.zeros_like(odd)
    area = max(1, int(solid.sum()))
    for i in range(1, n + 1):
        c = lab == i
        if 2 <= c.sum() <= 0.06 * area:
            ys, xs = np.nonzero(c)
            # not on the rim: a feature sits inside the body
            if ys.min() > 0 and xs.min() > 0 and solid[max(0, ys.min() - 2), xs.min():xs.max() + 1].all():
                keep |= c
    grown = keep.copy()
    pk = np.pad(keep, 1)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            grown |= pk[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
    return grown & solid


def _deform_master(rig: MasterRig, pose: dict) -> tuple[Image.Image, dict]:
    W, H = rig.size
    core = rig.core
    solid = core[..., 3] >= 128
    feat = rig.features if rig.features is not None else np.zeros((H, W), bool)
    ys, xs = np.nonzero(solid)
    box = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
    sx, sy, lean, lift = clamp_deform(pose["deform"], box, W, H, rig.fit.S[1])
    gx = (xs.min() + xs.max() + 1) / 2.0
    gy = float(ys.max() + 1)
    # keep the deformed body inside the canvas: slide the scaling center when a side would cross
    half = (box[2] - box[0]) * sx / 2.0
    gx = min(max(gx, 1 + half), W - 1 - half)
    liftp = lift * rig.fit.S[1]
    body = core.copy()
    if feat.any():   # the face is moved separately: paint the body's color under it
        keys = _keys(core)
        fk = np.where(feat, -1, keys)
        fk = _fill_from_neighbours(fk, feat)
        body = _unkeys(fk)
        body[~solid] = 0
    X, Y = np.meshgrid(np.arange(W) + 0.5, np.arange(H) + 0.5)
    # inverse map: output (X, Y) -> source
    src_y = gy - (gy - (Y + liftp)) / sy
    cx0 = (xs.min() + xs.max() + 1) / 2.0
    src_x = cx0 + (X - gx - lean * (gy - (Y + liftp))) / sx
    ix, iy = np.floor(src_x).astype(int), np.floor(src_y).astype(int)
    ok = (ix >= 0) & (iy >= 0) & (ix < W) & (iy < H)
    out = np.zeros_like(core)
    out[ok] = body[iy[ok], ix[ok]]
    if feat.any():
        fy, fx = np.nonzero(feat)
        cx, cy = fx.mean() + 0.5, fy.mean() + 0.5
        ny = gy - (gy - cy) * sy - liftp
        nx = gx + (cx - cx0) * sx + lean * (gy - ny)
        d = (int(round(nx - cx)), int(round(ny - cy)))
        ty, tx = fy + d[1], fx + d[0]
        okf = (tx >= 1) & (ty >= 1) & (tx < W - 1) & (ty < H - 1)
        out[ty[okf], tx[okf]] = core[fy[okf], fx[okf]]
    out[0, :] = out[-1, :] = 0
    out[:, 0] = out[:, -1] = 0
    if rig.fit.flipped:
        out = out[:, ::-1]
    return Image.fromarray(np.ascontiguousarray(out), "RGBA"), {"dy": 0}


def _fill_from_neighbours(keys: np.ndarray, holes: np.ndarray) -> np.ndarray:
    """Fill `holes` with the most common key among already-filled 4-neighbours, growing inward."""
    k = keys.copy()
    H, W = k.shape
    todo = holes.copy()
    for _ in range(max(H, W)):
        if not todo.any():
            break
        pad = np.pad(k, 1, constant_values=-1)
        changed = False
        for y, x in zip(*np.nonzero(todo)):
            nb = [pad[1 + y + dy, 1 + x + dx] for dy, dx in ((0, -1), (0, 1), (-1, 0), (1, 0))]
            nb = [v for v in nb if v >= 0]
            if nb:
                k[y, x] = max(set(nb), key=nb.count)
                todo[y, x] = False
                changed = True
        if not changed:
            break
    return k


# ---------------------------------------------------------------------------------------------
# Animating a master
# ---------------------------------------------------------------------------------------------


def animate_keyframes(master_core: Image.Image, rig: str, frame_names: list[str], facing: str | None = None,
                      archetype: str | None = None, loops: dict[str, list[str]] | None = None
                      ) -> tuple[dict[str, Image.Image], dict]:
    """Pose an outline-stripped master into `frame_names` (canonical names of `rig`). Frames are returned
    without the outer outline (the caller re-inks them). Info: ``{"archetype", "fit": {...}}``, plus
    ``"strides": {animation: px}`` for the `loops` (``{animation: frames}``) whose planted foot travels
    (:func:`walk_stride`, scaled to the master's pixels)."""
    from .drafts import _TABLE

    mr = rig_master(master_core, rig, archetype=archetype, facing=facing)
    if rig == "blob":
        mr.features = _blob_features(mr.core)
    poses = _poses_of(mr.fit.drawing)
    floor = rest_floor(mr)
    frames = {}
    for name in frame_names:
        if name not in poses:
            raise InputError(f"rig '{rig}' has no pose for frame '{name}'", param="frames")
        if name == "idle":
            frames[name] = master_core.copy()
            continue
        im, _ = pose_master(mr, poses[name], rest_floor=floor)
        frames[name] = im
    arche = next((a for a, v in _TABLE.items() if v[0] == mr.fit.drawing and bool(v[1]) == mr.fit.flipped), None)
    if arche is None:
        arche = next((a for a, v in _TABLE.items() if v[0] == mr.fit.drawing), None)
    info = {"archetype": arche, "fit": {"iou": mr.fit.iou, "mode": mr.fit.mode}}
    strides = {}
    for aname, seq in (loops or {}).items():
        d = walk_stride(mr.fit.drawing, tuple(seq)) if all(f in poses for f in seq) else None
        if d is not None:
            strides[aname] = round(d * mr.fit.S[0], 1)
    if strides:
        info["strides"] = strides
    return frames, info
