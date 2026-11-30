"""Round 2, track T2: keyframe animation (pose transfer from the blockout skeleton), the blob rig, the
second pose set for drafts and the blockout fixes. Measured against plan section 1.3 (A1 to A5) and the
T2 acceptance rows of round2.md section 4.4."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from mode8 import anim as A
from mode8 import drafts as D
from mode8.anim import (
    AIRBORNE_ANIMATIONS,
    RIG_ANIMATIONS,
    RIGS,
    animate_image,
    animate_sprite,
    infer_animations,
    validate_rig_spec,
)
from mode8.drafts import ARCHETYPE_INFO, ARCHETYPES, DRAFT_SIZES, LEGACY_SIZES, make_draft, make_draft_image
from mode8.errors import InputError
from mode8.keyframes import keyframe_drafts, pose_master, pose_names, rest_floor, rig_master, _poses_of
from mode8.lint import add_outer_outline, lint_image
from mode8.quality import checker_ratio
from mode8.ramps import oklab
from mode8.verify import check_animation_stability

REPO = Path(__file__).resolve().parents[1]
FIX = Path(__file__).resolve().parent / "anim_r2_fixtures"
PALETTES = sorted(str(p) for p in (REPO / "mode8" / "palettes").glob("*.gpl"))


def _master(name):
    return Image.open(FIX / name).convert("RGBA")


def _draft_master(archetype, size=None):
    return add_outer_outline(make_draft_image(archetype, None, size))


def _colors(im):
    a = np.asarray(im.convert("RGBA"))
    return {tuple(int(v) for v in c) for c in a[a[..., 3] >= 128][:, :3]}


# generated masters (round-1 GPU output) plus the blockouts themselves
MASTERS = {
    "knight_gen": ("knight_gen.png", "humanoid"),
    "knight_gen_b": ("knight_gen_b.png", "humanoid"),
    "wolf_gen": ("wolf_gen.png", "quadruped"),
    "slime_gen": ("slime_gen.png", "blob"),
}


def _cases():
    out = [(name, _master(f), rig) for name, (f, rig) in MASTERS.items()]
    for a in ARCHETYPES:
        rig = ARCHETYPE_INFO[a]["rig"]
        if rig and rig != "vehicle":
            out.append((a, _draft_master(a), rig))
    return out


class TestFrameSets(unittest.TestCase):
    def test_walks_and_runs_have_six_frames(self):
        for rig, anim in (("humanoid", "walk"), ("quadruped", "run"), ("topdown", "walk"), ("mech", "walk"),
                          ("boss_quadruped", "charge"), ("blob", "walk"), ("blob", "hop")):
            self.assertEqual(len(RIG_ANIMATIONS[rig][anim]["frames"]), 6, (rig, anim))

    def test_every_rig_idles_on_two_or_more_frames(self):
        self.assertIn("blob", RIGS)
        for rig in RIGS:
            idle = RIG_ANIMATIONS[rig]["idle"]["frames"]
            self.assertGreaterEqual(len(idle), 2, rig)
            self.assertEqual(idle[0], "idle", rig)

    def test_attacks_have_anticipation_strike_recovery(self):
        for rig in ("humanoid", "quadruped", "topdown", "boss_quadruped", "blob"):
            a = RIG_ANIMATIONS[rig]["attack"]
            self.assertEqual(a["frames"], ["windup", "attack", "recover"], rig)
            self.assertFalse(a["loop"])
            self.assertEqual(len(a["durations"]), 3)
            self.assertGreater(a["durations"][0], a["durations"][1], "anticipation is held longer than the strike")
        self.assertEqual(RIG_ANIMATIONS["mech"]["fire"]["frames"], ["windup", "fire", "recover"])

    def test_durations_match_frames(self):
        for rig, anims in RIG_ANIMATIONS.items():
            for name, a in anims.items():
                if "durations" in a:
                    self.assertEqual(len(a["durations"]), len(a["frames"]), (rig, name))
                    self.assertTrue(all(isinstance(d, int) and d >= 1 for d in a["durations"]))

    def test_infer_animations_groups_the_new_frames(self):
        names = ["idle", "idle_1", "idle_2", "idle_3", "walk_0", "walk_5", "windup", "attack", "recover", "hurt"]
        got = infer_animations(names)
        self.assertEqual(got["idle"]["frames"], ["idle", "idle_1", "idle_2", "idle_3"])
        self.assertEqual(got["attack"]["frames"], ["windup", "attack", "recover"])
        self.assertFalse(got["attack"]["loop"])
        # Mode 8 1.0 frames still fold the way they did
        old = infer_animations(["idle", "breath", "windup", "attack", "bank_left", "bank_right"])
        self.assertEqual(old["idle"]["frames"], ["idle", "breath"])
        self.assertEqual(old["attack"]["frames"], ["windup", "attack"])
        self.assertEqual(old["bank"]["frames"], ["bank_left", "bank_right"])
        self.assertIn("hop", AIRBORNE_ANIMATIONS)

    def test_custom_rig_durations_are_validated(self):
        spec = {"name": "t", "parts": {"a": {"box": [0, 0, 1, 1]}},
                "frames": {"f0": {"ops": [{"part": "a"}]}, "f1": {"ops": [{"part": "a", "dy": 1}]}},
                "animations": {"go": {"frames": ["f0", "f1"], "durations": [2, 1]}}}
        self.assertEqual(validate_rig_spec(spec)["animations"]["go"]["durations"], [2, 1])
        spec["animations"]["go"]["durations"] = [2]
        with self.assertRaises(InputError):
            validate_rig_spec(spec)


class TestPoseTransfer(unittest.TestCase):
    def test_fit_finds_the_archetype_and_the_facing(self):
        _, meta = animate_image(_draft_master("knight_left"), "humanoid", frames=["idle"])
        self.assertEqual((meta["method"], meta["archetype"], meta["facing"]), ("keyframes", "knight_left", "left"))
        _, meta = animate_image(_master("wolf_gen.png"), "quadruped", frames=["idle"])
        self.assertEqual((meta["archetype"], meta["facing"]), ("quadruped_right", "right"))
        self.assertGreater(meta["fit"]["iou"], 0.85)
        _, meta = animate_image(_master("knight_gen.png"), "humanoid", frames=["idle"])
        self.assertEqual(meta["archetype"], "knight_right")
        _, meta = animate_image(_master("knight_gen.png"), "humanoid", frames=["idle"], archetype="adventurer_right")
        self.assertEqual(meta["archetype"], "adventurer_right")
        with self.assertRaises(InputError) as cm:
            animate_image(_master("knight_gen.png"), "humanoid", archetype="quadruped_left")
        self.assertEqual(cm.exception.extra.get("param"), "archetype")

    def test_grounded_animations_keep_the_feet_planted(self):
        # A2: foot drift 0 on every grounded animation, and verify passes (the blob squashes on purpose,
        # so only its foot line is held)
        for name, m, rig in _cases():
            fr, meta = animate_image(m, rig)
            for aname, a in meta["animations"].items():
                if aname in AIRBORNE_ANIMATIONS:
                    continue
                rep = check_animation_stability({f: fr[f] for f in ["idle"] + [x for x in a["frames"] if x != "idle"]})
                with self.subTest(master=name, animation=aname):
                    if rig != "flyer":            # a hovering bat bobs on purpose; it has no foot line
                        self.assertEqual(rep["max_abs_foot_drift"], 0)
                    if rig not in A.DEFORMING_RIGS:
                        self.assertTrue(rep["pass"], rep["issues"])

    def test_unmoved_parts_are_pixel_identical(self):
        # A4: wherever the head or the torso shows in a walk frame it is the master's pixel, moved by a
        # whole-pixel offset (no boil), on generated masters as well as on the blockouts
        for name, rig, anim in (("knight_gen.png", "humanoid", "walk"), ("knight_gen_b.png", "humanoid", "walk"),
                                ("wolf_gen.png", "quadruped", "run")):
            m = _master(name)
            token = A._INK.set(A.own_outline_color(m) or (0, 0, 0))
            try:
                core = A._strip_outline(m)
            finally:
                A._INK.reset(token)
            mr = rig_master(core, rig)
            poses = _poses_of(mr.fit.drawing)
            src = np.asarray(core)
            floor = rest_floor(mr)
            for f in RIG_ANIMATIONS[rig][anim]["frames"]:
                im, info = pose_master(mr, poses[f], floor)
                out = np.asarray(im)
                for i, bone in enumerate(info["bones"]):
                    if bone not in ("head", "torso"):
                        continue
                    self.assertIn(i, info["shift"], f"{name} {f}: {bone} must not rotate")
                    dx, dy = info["shift"][i]
                    shown = mr.layers[i].visible[:, ::-1] if mr.fit.flipped else mr.layers[i].visible
                    ys, xs = np.nonzero(info["label"] == i)
                    keep = shown[ys - dy, xs - dx]   # the master's own pixels (not the inpainted hidden ones)
                    ys, xs = ys[keep], xs[keep]
                    with self.subTest(master=name, frame=f, bone=bone):
                        self.assertGreater(len(ys), 20)
                        self.assertTrue((out[ys, xs] == src[ys - dy, xs - dx]).all())

    def test_frames_use_only_the_master_colors(self):
        for name, m, rig in _cases():
            fr, _ = animate_image(m, rig)
            allowed = _colors(m) | {(0, 0, 0)}
            for f, im in fr.items():
                with self.subTest(master=name, frame=f):
                    self.assertLessEqual(_colors(im), allowed)
                    a = np.asarray(im)
                    self.assertTrue(set(np.unique(a[..., 3])) <= {0, 255})
                    self.assertEqual(im.size, m.size)

    def test_the_weapon_is_kept_through_the_attack(self):
        # A3 / T2-2: the weapon is the master's own pixels rotated about the hand: its pixel count stays
        # within 15% of the rest pose and it is never clipped away
        for name, m, rig in (("knight_gen", _master("knight_gen.png"), "humanoid"),
                             ("knight_gen_b", _master("knight_gen_b.png"), "humanoid"),
                             ("knight", _draft_master("knight_right"), "humanoid"),
                             ("wanderer", _draft_master("humanoid_right"), "humanoid"),
                             ("adventurer", _draft_master("adventurer_left"), "humanoid"),
                             ("topdown", _draft_master("topdown_hero"), "topdown"),
                             ("mech", _draft_master("mech_right"), "mech")):
            token = A._INK.set(A.own_outline_color(m) or (0, 0, 0))
            try:
                mr = rig_master(A._strip_outline(m), rig)
            finally:
                A._INK.reset(token)
            poses = _poses_of(mr.fit.drawing)
            floor = rest_floor(mr)
            base = pose_master(mr, poses["idle_1"], floor)[1]["bone_px"]["weapon"]
            seq = RIG_ANIMATIONS[rig]["fire" if rig == "mech" else "attack"]["frames"]
            for f in seq:
                n = pose_master(mr, poses[f], floor)[1]["bone_px"]["weapon"]
                with self.subTest(master=name, frame=f):
                    self.assertLess(abs(n - base), 0.15 * base, (n, base))

    def test_no_pose_pushes_the_figure_out_of_its_canvas(self):
        # every key of every rig stays inside the master's canvas (a lunge must not cut off a muzzle, a
        # swing must not cut off a blade): at most a few pixels more than the rest pose loses
        for name, m, rig in _cases():
            if rig == "blob":
                continue
            token = A._INK.set(A.own_outline_color(m) or (0, 0, 0))
            try:
                mr = rig_master(A._strip_outline(m), rig)
            finally:
                A._INK.reset(token)
            floor = rest_floor(mr)
            poses = _poses_of(mr.fit.drawing)
            base = pose_master(mr, poses["idle_1"], floor)[1]["clipped"]
            for k, p in poses.items():
                with self.subTest(master=name, pose=k):
                    self.assertLessEqual(pose_master(mr, p, floor)[1]["clipped"] - base, 8)

    def test_attack_draws_no_new_bars(self):
        # the round-1 rig drew the swing as a one-color rectangle; every long one-color run of an attack
        # frame now comes from the master (its own colors, never a fresh primitive)
        m = _master("knight_gen.png")
        fr, meta = animate_image(m, "humanoid", frames=["attack"])
        allowed = _colors(m) | {(0, 0, 0)}
        for f in meta["animations"]["attack"]["frames"]:
            self.assertLessEqual(_colors(fr[f]), allowed)

    def test_legacy_size_masters_animate(self):
        m = _draft_master("knight_right", LEGACY_SIZES["knight_right"])
        fr, meta = animate_image(m, "humanoid", frames=["walk"])
        self.assertEqual(len(meta["animations"]["walk"]["frames"]), 6)
        rep = check_animation_stability({"idle": animate_image(m, "humanoid", frames=["idle"])[0]["idle"], **fr})
        self.assertEqual(rep["max_abs_foot_drift"], 0)

    def test_animate_sprite_reports_the_fit_and_writes_durations(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "knight.png"
            _master("knight_gen.png").save(src)
            res = animate_sprite(str(src), "humanoid", str(Path(td) / "out"), prefix="hero")
            self.assertEqual(res["method"], "keyframes")
            self.assertEqual(res["archetype"], "knight_right")
            side = json.loads(Path(res["timing_sidecar"]).read_text())
            self.assertEqual(side["animations"]["attack"]["durations"], [2, 1, 2])
            self.assertEqual(len(side["animations"]["walk"]["frames"]), 6)
            self.assertEqual(len(res["frames"]), len(res["frame_names"]))
            # B-fix: the walk records how far the planted foot travels per cycle, in the sidecar and the report
            self.assertEqual(side["animations"]["walk"]["stride_px"], res["animations"]["walk"]["stride_px"])
            self.assertGreater(side["animations"]["walk"]["stride_px"], 20)
            self.assertNotIn("stride_px", side["animations"]["idle"])
            self.assertNotIn("stride_px", side["animations"]["attack"])


class TestWalkCycle(unittest.TestCase):
    """B-fix (round 2): the 6-frame walk has two contact poses (frames 0 and 3: both feet on the foot line at
    the widest stride), the planted foot moves back the same distance every frame, and the timing records
    `stride_px` so an engine can move the actor without the feet sliding."""

    LEGGED = ("knight_gen", "knight_gen_b", "knight_right", "knight_left", "adventurer_right", "humanoid_right",
              "humanoid_left", "mech_right", "mech_left")

    def _rig(self, name, m, rig):
        token = A._INK.set(A.own_outline_color(m) or (0, 0, 0))
        try:
            mr = rig_master(A._strip_outline(m), rig)
        finally:
            A._INK.reset(token)
        return mr, rest_floor(mr), _poses_of(mr.fit.drawing)

    def _feet_on_the_ground(self, mr, floor, pose):
        """{foot bone: (first, last) column of its pixels on the frame's lowest foot row}."""
        _, info = pose_master(mr, pose, rest_floor=floor)
        lab, bones = info["label"], info["bones"]
        feet = np.isin(lab, [i for i, b in enumerate(bones) if b in ("foot_n", "foot_f")])
        row = int(np.nonzero(feet.any(axis=1))[0].max())
        out = {}
        for fb in ("foot_n", "foot_f"):
            xs = np.nonzero(np.isin(lab[row], [i for i, b in enumerate(bones) if b == fb]))[0]
            if len(xs):
                out[fb] = (int(xs.min()), int(xs.max()))
        return out

    def test_frames_0_and_3_are_contacts(self):
        for name, m, rig in _cases():
            if name not in self.LEGGED:
                continue
            mr, floor, poses = self._rig(name, m, rig)
            for k in range(6):
                down = self._feet_on_the_ground(mr, floor, poses[f"walk_{k}"])
                with self.subTest(master=name, frame=k):
                    if k in (0, 3):
                        self.assertEqual(set(down), {"foot_n", "foot_f"}, "a contact has both feet down")
                    else:
                        self.assertEqual(len(down), 1, "between the contacts one foot swings")

    def test_the_contacts_show_two_feet_on_the_ground_row(self):
        # the measure the site's walk check uses: two separate runs of pixels on the frame's lowest row
        for name, m, rig in _cases():
            if rig != "humanoid":
                continue
            fr, _ = animate_image(m, rig, frames=["walk"])
            for k in (0, 3):
                a = np.asarray(fr[f"walk_{k}"])[..., 3] >= 128
                row = a[np.nonzero(a.any(axis=1))[0].max()]
                xs = np.nonzero(row)[0]
                with self.subTest(master=name, frame=k):
                    self.assertGreater(int(np.diff(xs).max()), 2, "the two feet touch")

    def test_the_planted_foot_does_not_slide(self):
        # moved forward by stride/6 per frame, the planted foot's heel (frames 0-2) and toe (2-3) stay put
        for name, m, rig in _cases():
            if name not in self.LEGGED:
                continue
            fr, meta = animate_image(m, rig, frames=["walk"])
            stride = meta["animations"]["walk"]["stride_px"]
            mr, floor, poses = self._rig(name, m, rig)
            sign = -1 if meta["facing"] == "left" else 1
            for lead, k0 in (("foot_n", 0), ("foot_f", 3)):
                heel, toe = [], []
                for j in range(4):
                    k = (k0 + j) % 6
                    span = self._feet_on_the_ground(mr, floor, poses[f"walk_{k}"])[lead]   # output columns
                    # along the walking direction (forward), the actor moved forward j * stride / 6
                    world = [sign * x + j * stride / 6 for x in (span if sign > 0 else span[::-1])]
                    heel.append(world[0])
                    toe.append(world[1])
                with self.subTest(master=name, foot=lead):
                    self.assertLessEqual(max(heel[:3]) - min(heel[:3]), 2.5, heel)
                    self.assertLessEqual(abs(toe[3] - toe[2]), 2.5, toe)

    def test_stride_rides_on_every_legged_locomotion_loop(self):
        for name, m, rig in _cases():
            _, meta = animate_image(m, rig)
            got = {a: v["stride_px"] for a, v in meta["animations"].items() if "stride_px" in v}
            want = {"humanoid": {"walk"}, "mech": {"walk"}, "quadruped": {"run"}, "boss_quadruped": {"charge"}}
            with self.subTest(master=name):
                self.assertEqual(set(got), want.get(rig, set()))   # blob crawl, top-down walk, bat: no stride
                for px in got.values():
                    self.assertGreater(px, 0.25 * m.width)
                    self.assertLess(px, 1.5 * m.width)
        # mirrored masters walk the same distance; a partial walk has no cycle to measure
        r = animate_image(_draft_master("knight_right"), "humanoid", frames=["walk"])[1]["animations"]["walk"]
        l = animate_image(_draft_master("knight_left"), "humanoid", frames=["walk"])[1]["animations"]["walk"]
        self.assertEqual(r["stride_px"], l["stride_px"])
        part = animate_image(_draft_master("knight_right"), "humanoid", frames=["walk_0", "walk_1"])[1]
        self.assertNotIn("stride_px", part["animations"]["walk"])
        # a legacy-size master scales the stride with the fit
        small = animate_image(_draft_master("knight_right", LEGACY_SIZES["knight_right"]), "humanoid",
                              frames=["walk"])[1]["animations"]["walk"]["stride_px"]
        self.assertAlmostEqual(small, r["stride_px"] / 2, delta=1.0)

    def test_the_walk_bobs_and_lifts_the_swing_foot(self):
        # a confident walk, not a shuffle: the body is lowest after a contact and highest while passing,
        # and the swing foot clears the ground by a few pixels
        m = _draft_master("knight_right")
        mr, floor, poses = self._rig("knight_right", m, "humanoid")
        dys = [pose_master(mr, poses[f"walk_{k}"], rest_floor=floor)[1]["dy"] for k in range(6)]
        self.assertEqual(dys[:3], dys[3:])
        self.assertGreater(dys[1], dys[2])                     # down below passing (dy: px the body sank)
        self.assertGreaterEqual(dys[1] - dys[2], 2)
        _, info = pose_master(mr, poses["walk_2"], rest_floor=floor)
        lab, bones = info["label"], info["bones"]
        swing = np.isin(lab, [i for i, b in enumerate(bones) if b == "foot_f"])
        if swing.any():
            self.assertLessEqual(int(np.nonzero(swing.any(axis=1))[0].max()), floor - 2)


class TestBlobRig(unittest.TestCase):
    def test_slime_animates_with_no_rig_file(self):
        self.assertEqual(ARCHETYPE_INFO["slime"]["rig"], "blob")
        for m in (_draft_master("slime"), _master("slime_gen.png")):
            fr, meta = animate_image(m, ARCHETYPE_INFO["slime"]["rig"])
            self.assertEqual(meta["method"], "keyframes")
            self.assertEqual(set(meta["animations"]), {"idle", "walk", "hop", "attack", "hurt"})
            ink = A.own_outline_color(m) or (0, 0, 0)
            for f, im in fr.items():
                a = np.asarray(im)
                border = np.concatenate([a[0], a[-1], a[:, 0], a[:, -1]])
                border = border[border[:, 3] >= 128][:, :3]
                self.assertTrue(all(tuple(int(v) for v in c) == ink for c in border), f"{f}: body clipped at the edge")

    def test_squash_and_stretch_change_the_shape_not_the_face(self):
        m = _master("slime_gen.png")
        fr, _ = animate_image(m, "blob", frames=["idle", "walk", "hop"])

        def box(im):
            a = np.asarray(im)[..., 3] >= 128
            ys, xs = np.nonzero(a)
            return xs.max() - xs.min() + 1, ys.max() - ys.min() + 1

        w0, h0 = box(fr["idle"])
        w, h = box(fr["hop_0"])   # anticipation squash: lower, at least as wide
        self.assertLess(h, h0)
        self.assertGreaterEqual(w / h, w0 / h0 + 0.1)
        w, h = box(fr["hop_1"])   # launch stretch: taller than wide compared to the rest
        self.assertLess(w / h, w0 / h0 - 0.1)
        # grounded frames stand on the master's base line, airborne hop frames leave it
        rows = {f: np.nonzero((np.asarray(im)[..., 3] >= 128).any(axis=1))[0][-1] for f, im in fr.items()}
        self.assertEqual({rows[f] for f in ("idle", "walk_1", "walk_3", "hop_0", "hop_5")}, {rows["idle"]})
        self.assertLess(rows["hop_2"], rows["idle"])


class TestPoseSet(unittest.TestCase):
    def test_every_pose_is_a_valid_blockout(self):
        # T2-7: each pose passes the round-1 blockout checks
        for a in ARCHETYPES:
            if ARCHETYPE_INFO[a]["mirror_of"]:
                continue
            poses = ARCHETYPE_INFO[a]["poses"]
            self.assertEqual(poses, pose_names(a))
            self.assertEqual(poses[0], "idle")
            grounded_fig = a not in ("flyer", "starfighter", "portrait_bust")
            for p in poses:
                im = make_draft_image(a, None, pose=p)
                m = np.asarray(im)[..., 3] == 255
                with self.subTest(archetype=a, pose=p):
                    self.assertEqual(im.size, DRAFT_SIZES[a])
                    self.assertTrue(set(np.unique(np.asarray(im)[..., 3])) <= {0, 255})
                    self.assertNotIn((0, 0, 0), _colors(im))
                    self.assertFalse(m[0].any() or m[-1].any() or m[:, 0].any() or m[:, -1].any())
                    self.assertEqual(checker_ratio(im), 0.0)
                    if grounded_fig and _poses_of(D._TABLE[a][0])[p].get("ground", True):
                        self.assertEqual(np.nonzero(m.any(axis=1))[0][-1], im.height - 2)
                    if a not in ("shrine",) and not a.startswith("isometric"):
                        self.assertGreaterEqual(len(_colors(im)), 8)
                    self.assertTrue(lint_image(im, size=DRAFT_SIZES[a])["pass"])

    def test_second_pose_set_per_family(self):
        for a in ("knight_right", "humanoid_right", "adventurer_right", "topdown_hero"):
            self.assertLessEqual({"attack", "run", "hurt", "jump", "windup", "recover"}, set(pose_names(a)), a)
        self.assertLessEqual({"fire", "run", "hurt", "jump", "windup", "recover"}, set(pose_names("mech_right")))
        for a in ("quadruped_left", "boss_quadruped_left"):
            self.assertLessEqual({"attack", "run", "hurt", "jump"}, set(pose_names(a)), a)
        self.assertLessEqual({"attack", "hurt", "jump"}, set(pose_names("slime")))

    def test_poses_mirror_and_render_at_legacy_sizes(self):
        for p in ("walk_2", "attack", "jump"):
            r = make_draft_image("knight_right", pose=p)
            left = make_draft_image("knight_left", pose=p)
            self.assertEqual(left.tobytes(), r.transpose(Image.FLIP_LEFT_RIGHT).tobytes())
            small = make_draft_image("knight_right", None, LEGACY_SIZES["knight_right"], pose=p)
            self.assertEqual(small.size, LEGACY_SIZES["knight_right"])

    def test_poses_differ_from_rest_and_report(self):
        rest = make_draft_image("knight_right")
        self.assertNotEqual(make_draft_image("knight_right", pose="attack").tobytes(), rest.tobytes())
        self.assertEqual(make_draft_image("knight_right", pose="idle").tobytes(), rest.tobytes())
        with tempfile.TemporaryDirectory() as td:
            rep = make_draft("knight_right", str(Path(td) / "k.png"), pose="run")
            self.assertEqual(rep["pose"], "run")
            self.assertNotIn("pose", make_draft("knight_right", str(Path(td) / "j.png")))
        with self.assertRaises(InputError) as cm:
            make_draft_image("knight_right", pose="moonwalk")
        self.assertEqual(cm.exception.extra.get("param"), "pose")

    def test_keyframe_drafts_follow_the_rig(self):
        got = keyframe_drafts("knight_right", "walk")
        self.assertEqual(list(got), [f"walk_{i}" for i in range(6)])
        self.assertEqual(len({im.tobytes() for im in got.values()}), 6)
        with self.assertRaises(InputError):
            keyframe_drafts("knight_right", "fly")


class TestBlockoutFixes(unittest.TestCase):
    # palettes too small to give a material three values (a 2-color palette), and the two palettes whose
    # greens stop at two tones: the slime keeps two values there rather than borrow a grey or a black
    KNOWN_SHORT = {("cyberpunk_neon", "slime"), ("vibrant_16", "slime")}

    def test_no_dither_and_three_values_per_region_on_every_palette(self):
        for pal in [None] + PALETTES:
            pname = Path(pal).stem if pal else "default"
            for a in ARCHETYPES:
                if ARCHETYPE_INFO[a]["mirror_of"]:
                    continue
                im = make_draft_image(a, pal)
                arr = np.asarray(im)
                with self.subTest(palette=pname, archetype=a):
                    self.assertEqual(checker_ratio(im), 0.0)
                    if pname == "monochrome_1bit" or (pname, a) in self.KNOWN_SHORT:
                        continue
                    role_idx, tone, names = D._render_cached(D._TABLE[a][0], *DRAFT_SIZES[a])
                    area = (role_idx >= 0).sum()
                    for r, name in enumerate(names):
                        sel = role_idx == r
                        if sel.sum() >= 0.12 * area:
                            L = oklab(np.unique(arr[sel][:, :3], axis=0).astype(float))[:, 0]
                            self.assertGreaterEqual(len(L), 3, f"{name} has {len(L)} values")

    def test_a_region_never_mixes_two_hue_families(self):
        # the slime on a 10-color palette was yellow with a tan slab: one region, two ramps
        from mode8.ramps import hue_delta, oklch

        for pal in ("nes_crimson_hero", "nes_ember_beast", "vibrant_16", "cyberpunk_neon"):
            ramps = D._ramps_for(pal, complete=True)   # what a major region of these materials is drawn with
            for role in ("slime", "fur", "metal", "hide", "armor"):
                lch = oklch(np.array(ramps[role], float))
                chrom = lch[lch[:, 1] > 0.04]
                if len(chrom) >= 2:
                    spread = max(abs(hue_delta(float(chrom[0, 2]), float(h))) for h in chrom[:, 2])
                    self.assertLessEqual(spread, 75.0, (pal, role))
                self.assertFalse(((lch[:, 1] <= 0.04) & (lch[:, 0] < 0.3)).any() and len(chrom) >= 2, (pal, role))

    def test_faces_read_at_1x(self):
        # the knight's visor slit and the adventurer's eye are the darkest tone in their head region
        for a, box in (("knight_right", (34, 9, 42, 14)), ("adventurer_right", (36, 8, 42, 18)),
                       ("humanoid_right", (36, 8, 42, 18))):
            im = np.asarray(make_draft_image(a))
            L = oklab(im[..., :3].astype(float))[..., 0]
            x0, y0, x1, y1 = box
            vals = L[y0:y1, x0:x1][im[y0:y1, x0:x1, 3] == 255]
            self.assertGreater(float(np.median(vals) - vals.min()), 0.2, a)

    def test_bat_wings_are_a_bat(self):
        im = make_draft_image("flyer")
        m = np.asarray(im)[..., 3] == 255
        ys, xs = np.nonzero(m)
        self.assertGreaterEqual(xs.max() - xs.min() + 1, 40)   # spread wings
        # the trailing edge is scalloped: below the wing bones the membrane's lower edge rises and falls
        bottom = [np.nonzero(m[:, x])[0].max() for x in range(xs.min() + 1, 18) if m[:, x].any()]
        turns = sum(1 for a, b, c in zip(bottom, bottom[1:], bottom[2:]) if (b - a) * (c - b) < 0)
        self.assertGreaterEqual(turns, 2)


if __name__ == "__main__":
    unittest.main()
