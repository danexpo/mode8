"""Tests for mode8.boxes: pivots, hurtboxes, hitboxes, collision polygons and Godot 4 scene export.

The optional live check loads a generated `.tscn` + `.tres` + atlas in a throwaway Godot 4 project
headlessly (skipped when no `godot` binary is installed).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from mode8 import boxes, parts
from mode8.anim import RIG_ANIMATIONS, animate_image
from mode8.drafts import make_draft_image
from mode8.lint import add_outer_outline

REPO_ROOT = Path(__file__).resolve().parent.parent
CRIMSON = str(REPO_ROOT / "mode8" / "palettes" / "nes_crimson_hero.gpl")  # BC12: artkit/ is gone


def _rect(size, box, color=(200, 40, 40, 255)) -> Image.Image:
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    x0, y0, x1, y1 = box
    arr = np.asarray(im).copy()
    arr[y0:y1, x0:x1] = color
    return Image.fromarray(arr, "RGBA")


def _from_mask(mask: np.ndarray) -> Image.Image:
    arr = np.zeros(mask.shape + (4,), dtype=np.uint8)
    arr[mask] = (90, 120, 200, 255)
    return Image.fromarray(arr, "RGBA")


def _master(archetype: str) -> Image.Image:
    return add_outer_outline(make_draft_image(archetype, CRIMSON))


def _inside(box: dict, size) -> bool:
    return box["x"] >= 0 and box["y"] >= 0 and box["w"] > 0 and box["h"] > 0 and \
        box["x"] + box["w"] <= size[0] and box["y"] + box["h"] <= size[1]


def _polygon_area2(poly) -> int:
    return sum(poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1]
               for i in range(len(poly)))


def _is_convex(poly) -> bool:
    n = len(poly)
    signs = set()
    for i in range(n):
        o, a, b = poly[i], poly[(i + 1) % n], poly[(i + 2) % n]
        c = (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
        if c == 0:
            return False  # collinear / repeated vertex = degenerate for CollisionPolygon2D
        signs.add(c > 0)
    return len(signs) == 1


def _point_in_convex(poly, p) -> bool:
    n = len(poly)
    sign = None
    for i in range(n):
        o, a = poly[i], poly[(i + 1) % n]
        c = (a[0] - o[0]) * (p[1] - o[1]) - (a[1] - o[1]) * (p[0] - o[0])
        if c == 0:
            continue
        if sign is None:
            sign = c > 0
        elif (c > 0) != sign:
            return False
    return True


class PivotTests(unittest.TestCase):
    def test_feet_pivot_of_opaque_bounds(self):
        im = _rect((16, 20), (4, 3, 10, 17))
        self.assertEqual(boxes.pivot_from_master(im), [7, 17])

    def test_pivot_rounds_half_pixel_center(self):
        im = _rect((16, 20), (3, 0, 8, 12))  # (3 + 8) / 2 = 5.5
        self.assertEqual(boxes.pivot_from_master(im), [int(round(5.5)), 12])

    def test_low_alpha_ignored(self):
        im = _rect((16, 16), (2, 2, 6, 6))
        arr = np.asarray(im).copy()
        arr[10:16, 10:16] = (255, 255, 255, 100)  # translucent glow is not ground contact
        self.assertEqual(boxes.pivot_from_master(Image.fromarray(arr, "RGBA")), [4, 6])

    def test_transparent_fallback(self):
        self.assertEqual(boxes.pivot_from_master(Image.new("RGBA", (15, 9), (0, 0, 0, 0))), [7, 9])

    def test_offset_plants_feet_on_origin(self):
        m = _master("knight_right")
        px, py = boxes.pivot_from_master(m)
        alpha = np.asarray(m)[..., 3] >= 128
        last_row = np.flatnonzero(alpha.any(axis=1))[-1]
        self.assertEqual(last_row - py, -1)  # the last opaque row sits directly above y = 0
        self.assertTrue(0 <= px <= m.width)


class HurtboxTests(unittest.TestCase):
    def test_inset_core_box(self):
        im = _rect((20, 20), (2, 3, 12, 18))
        self.assertEqual(boxes.hurtbox_from_image(im), {"x": 3, "y": 4, "w": 8, "h": 13})

    def test_tiny_sprite_not_inset(self):
        im = _rect((10, 10), (2, 2, 6, 5))  # 4x3: both axes < 6
        self.assertEqual(boxes.hurtbox_from_image(im), {"x": 2, "y": 2, "w": 4, "h": 3})

    def test_inset_per_axis(self):
        im = _rect((20, 20), (2, 2, 10, 5))  # 8 wide, 3 tall
        self.assertEqual(boxes.hurtbox_from_image(im), {"x": 3, "y": 2, "w": 6, "h": 3})

    def test_empty_is_none(self):
        self.assertIsNone(boxes.hurtbox_from_image(Image.new("RGBA", (8, 8), (0, 0, 0, 0))))

    def test_parts_bound_body_only(self):
        mask = np.zeros((24, 32), bool)
        mask[4:20, 4:14] = True    # body
        mask[8:11, 18:30] = True   # detached sword
        im = _from_mask(mask)
        p = np.zeros((24, 32), np.uint8)
        p[4:12, 4:14] = 5          # head
        p[12:20, 4:14] = 4         # torso
        p[8:11, 18:30] = 6         # weapon
        hb = boxes.hurtbox_from_image(im, p, {4, 5})
        self.assertEqual(hb, {"x": 4, "y": 4, "w": 10, "h": 16})
        self.assertLess(hb["x"] + hb["w"], 18)  # the sword is not damageable body

    def test_parts_without_body_pixels_fall_back(self):
        im = _rect((20, 20), (2, 3, 12, 18))
        p = np.zeros((20, 20), np.uint8)
        self.assertEqual(boxes.hurtbox_from_image(im, p, {4}), boxes.hurtbox_from_image(im))
        self.assertEqual(boxes.hurtbox_from_image(im, p, set()), boxes.hurtbox_from_image(im))

    def test_mismatched_parts_ignored(self):
        im = _rect((20, 20), (2, 3, 12, 18))
        p = np.full((10, 10), 4, np.uint8)
        self.assertEqual(boxes.hurtbox_from_image(im, p, {4}), boxes.hurtbox_from_image(im))


class HitboxTests(unittest.TestCase):
    def test_fallback_right_leading_edge(self):
        im = _rect((40, 30), (5, 2, 25, 30))
        hb = boxes.hitbox_from_frame(im)
        self.assertTrue(_inside(hb, im.size))
        self.assertEqual(hb["x"] + hb["w"], 27)        # protrudes 2px past the right edge (25)
        self.assertGreaterEqual(hb["x"], 25 - 8)       # within the right 40% of the 20px body
        self.assertGreater(hb["y"], 2)                 # upper-mid body, not the head top
        self.assertLess(hb["y"] + hb["h"], 30)         # nor the feet

    def test_fallback_left_leading_edge(self):
        im = _rect((40, 30), (10, 2, 30, 30))
        hb = boxes.hitbox_from_frame(im, facing="left")
        self.assertEqual(hb["x"], 8)                   # 2px forward of the left edge (10)
        self.assertLessEqual(hb["x"] + hb["w"], 10 + 8)
        right = boxes.hitbox_from_frame(im, facing="right")
        self.assertGreater(right["x"], hb["x"])

    def test_fallback_clamped_to_canvas(self):
        im = _rect((20, 20), (0, 0, 20, 20))
        for facing in ("left", "right", None):
            hb = boxes.hitbox_from_frame(im, facing=facing)
            self.assertTrue(_inside(hb, im.size), (facing, hb))

    def test_fallback_hollow_band_straddles_edge(self):
        mask = np.zeros((30, 30), bool)
        mask[0:3, 5:25] = True     # head bar
        mask[25:30, 5:25] = True   # feet bar; nothing opaque in the upper-mid band
        hb = boxes.hitbox_from_frame(_from_mask(mask))
        self.assertTrue(_inside(hb, (30, 30)))
        self.assertEqual(hb["x"] + hb["w"], 27)

    def test_empty_is_none(self):
        self.assertIsNone(boxes.hitbox_from_frame(Image.new("RGBA", (8, 8), (0, 0, 0, 0))))

    def test_bad_facing_raises(self):
        with self.assertRaises(ValueError):
            boxes.hitbox_from_frame(_rect((8, 8), (1, 1, 6, 6)), facing="up")

    def test_parts_weapon_box_with_margin(self):
        mask = np.zeros((24, 32), bool)
        mask[4:20, 4:14] = True
        mask[8:11, 16:28] = True
        im = _from_mask(mask)
        p = np.zeros((24, 32), np.uint8)
        p[4:20, 4:14] = 4
        p[8:11, 16:28] = 6
        hb = boxes.hitbox_from_frame(im, p, {6}, facing="right")
        self.assertEqual(hb, {"x": 15, "y": 7, "w": 14, "h": 5})

    def test_parts_weapon_margin_clamped(self):
        mask = np.zeros((16, 16), bool)
        mask[0:16, 10:16] = True
        p = np.zeros((16, 16), np.uint8)
        p[0:16, 10:16] = 3
        hb = boxes.hitbox_from_frame(_from_mask(mask), p, {3})
        self.assertEqual(hb, {"x": 9, "y": 0, "w": 7, "h": 16})

    def test_parts_follow_limb_pushed_forward(self):
        # Part map painted on the master; the frame pushes the sword 3px forward.
        p = np.zeros((24, 40), np.uint8)
        p[4:20, 4:14] = 4
        p[8:11, 16:26] = 6
        mask = np.zeros((24, 40), bool)
        mask[4:20, 4:14] = True
        mask[8:11, 19:29] = True
        hb = boxes.hitbox_from_frame(_from_mask(mask), p, {6}, facing="right")
        self.assertEqual(hb["x"] + hb["w"], 30)  # reaches the moved tip (29) + 1px margin

    def test_parts_infers_left_facing(self):
        p = np.zeros((24, 32), np.uint8)
        p[4:20, 18:28] = 4
        p[8:11, 2:14] = 6
        mask = p > 0
        hb = boxes.hitbox_from_frame(_from_mask(mask), p, {6})
        self.assertEqual(hb, {"x": 1, "y": 7, "w": 14, "h": 5})

    def test_parts_without_weapon_fall_back(self):
        im = _rect((40, 30), (5, 2, 25, 30))
        p = np.full((30, 40), 4, np.uint8)
        self.assertEqual(boxes.hitbox_from_frame(im, p, {6}), boxes.hitbox_from_frame(im))
        self.assertEqual(boxes.hitbox_from_frame(im, None, {6}), boxes.hitbox_from_frame(im))


class CollisionPolygonTests(unittest.TestCase):
    def _check(self, im, max_points=8):
        poly = boxes.collision_polygon(im, max_points)
        self.assertGreaterEqual(len(poly), 3)
        self.assertLessEqual(len(poly), max(3, max_points))
        self.assertTrue(all(isinstance(v, int) for pt in poly for v in pt))
        self.assertTrue(all(len(pt) == 2 for pt in poly))
        self.assertTrue(_is_convex(poly), poly)
        self.assertNotEqual(_polygon_area2(poly), 0)
        self.assertEqual(len({tuple(p) for p in poly}), len(poly))
        w, h = im.size
        self.assertTrue(all(0 <= x <= w and 0 <= y <= h for x, y in poly))
        return poly

    def test_rectangle_is_four_corners(self):
        poly = self._check(_rect((20, 20), (3, 4, 9, 15)))
        self.assertEqual(sorted(map(tuple, poly)), [(3, 4), (3, 15), (9, 4), (9, 15)])

    def test_single_pixel_square(self):
        poly = self._check(_rect((5, 5), (2, 2, 3, 3)))
        self.assertEqual(sorted(map(tuple, poly)), [(2, 2), (2, 3), (3, 2), (3, 3)])

    def test_thin_line_non_degenerate(self):
        self._check(_rect((12, 12), (1, 5, 11, 6)))
        self._check(_rect((12, 12), (5, 0, 6, 12)))

    def test_empty(self):
        self.assertEqual(boxes.collision_polygon(Image.new("RGBA", (8, 8), (0, 0, 0, 0))), [])

    def test_hull_covers_all_pixels_when_unsimplified(self):
        yy, xx = np.mgrid[0:32, 0:32]
        disk = (xx - 15.5) ** 2 + (yy - 15.5) ** 2 <= 12 ** 2
        im = _from_mask(disk)
        poly = self._check(im, max_points=999)
        for y, x in zip(*np.nonzero(disk)):
            self.assertTrue(_point_in_convex(poly, (x + 0.5, y + 0.5)))

    def test_max_points_respected(self):
        yy, xx = np.mgrid[0:32, 0:32]
        im = _from_mask((xx - 15.5) ** 2 + (yy - 15.5) ** 2 <= 12 ** 2)
        for k in (3, 4, 5, 8, 12):
            self.assertLessEqual(len(self._check(im, k)), k)
        self.assertEqual(len(boxes.collision_polygon(im, 1)), 3)  # clamped to a triangle

    def test_real_sprites(self):
        for arch in ("knight_right", "mech_right", "slime"):
            try:
                m = _master(arch)
            except (KeyError, ValueError):
                continue
            self._check(m)


class ComputeFrameBoxesTests(unittest.TestCase):
    def _rig(self, archetype, rig):
        m = _master(archetype)
        frames, meta = animate_image(m, rig, facing="right")
        return m, frames, meta

    def _assert_common(self, b, frames, size):
        # BC13: `body` (the CharacterBody2D shape, fitted to the feet) and `bounds` (a static prop's shape).
        self.assertEqual(set(b), {"pivot", "frame_size", "body", "bounds", "collision_polygon", "hitbox_frames",
                                  "frames"})
        self.assertEqual(b["frame_size"], list(size))
        self.assertTrue(_inside(b["body"], size))
        self.assertTrue(_inside(b["bounds"], size))
        # The body stands on the feet pivot: its bottom edge is the pivot row, within the opaque bounds.
        self.assertEqual(b["body"]["y"] + b["body"]["h"], b["pivot"][1])
        self.assertGreaterEqual(b["body"]["x"], b["bounds"]["x"])
        self.assertLessEqual(b["body"]["x"] + b["body"]["w"], b["bounds"]["x"] + b["bounds"]["w"])
        self.assertEqual(set(b["frames"]), set(frames))
        for fname, fb in b["frames"].items():
            self.assertTrue(_inside(fb["hurtbox"], size), fname)
            if fb["hitbox"] is not None:
                self.assertTrue(_inside(fb["hitbox"], size), fname)
        self.assertGreaterEqual(len(b["collision_polygon"]), 3)

    def test_humanoid_windup_has_no_hitbox(self):
        m, frames, meta = self._rig("knight_right", "humanoid")
        b = boxes.compute_frame_boxes(frames, master=m, animations=meta["animations"])
        self._assert_common(b, frames, m.size)
        self.assertEqual(b["hitbox_frames"], ["attack"])
        self.assertIsNone(b["frames"]["windup"]["hitbox"])
        self.assertIsNotNone(b["frames"]["attack"]["hitbox"])
        for f in ("idle", "walk_0", "jump", "hurt"):
            self.assertIsNone(b["frames"][f]["hitbox"], f)
        self.assertEqual(b["pivot"], boxes.pivot_from_master(m))
        hit = b["frames"]["attack"]["hitbox"]
        self.assertGreater(hit["x"] + hit["w"] / 2, b["pivot"][0])  # strikes in front (right)

    def test_mech_fire_has_hitbox(self):
        m, frames, meta = self._rig("mech_right", "mech")
        b = boxes.compute_frame_boxes(frames, master=m, animations=meta["animations"])
        self._assert_common(b, frames, m.size)
        self.assertEqual(b["hitbox_frames"], ["fire"])
        self.assertIsNone(b["frames"]["windup"]["hitbox"])
        self.assertIsNotNone(b["frames"]["fire"]["hitbox"])

    def test_reference_defaults_to_idle_frame(self):
        m, frames, meta = self._rig("knight_right", "humanoid")
        b = boxes.compute_frame_boxes(frames, animations=meta["animations"])
        self.assertEqual(b["pivot"], boxes.pivot_from_master(frames["idle"]))
        no_idle = {k: v for k, v in frames.items() if k != "idle"}
        b2 = boxes.compute_frame_boxes(no_idle)
        self.assertEqual(b2["pivot"], boxes.pivot_from_master(next(iter(no_idle.values()))))

    def test_hitbox_frames_from_names_without_animations(self):
        m, frames, _meta = self._rig("knight_right", "humanoid")
        b = boxes.compute_frame_boxes(frames)
        self.assertEqual(b["hitbox_frames"], ["attack"])
        im = frames["attack"]
        named = {"idle": frames["idle"], "slash_0": im, "slash_1": im, "attack_windup": im,
                 "strike": im, "fireball": im, "cast_windup_1": im}
        b = boxes.compute_frame_boxes(named)
        self.assertEqual(b["hitbox_frames"], ["slash_0", "slash_1", "strike", "fireball"])
        self.assertIsNone(b["frames"]["attack_windup"]["hitbox"])
        self.assertIsNone(b["frames"]["cast_windup_1"]["hitbox"])

    def test_custom_hitbox_anims_and_other_rigs(self):
        im = _rect((16, 16), (2, 2, 14, 16))
        frames = {"idle": im, "charge_0": im, "charge_1": im, "cast": im}
        anims = RIG_ANIMATIONS["boss_quadruped"]
        b = boxes.compute_frame_boxes(frames, animations=anims)
        self.assertEqual(b["hitbox_frames"], ["cast"])
        b = boxes.compute_frame_boxes(frames, animations=anims, hitbox_anims=("charge",))
        self.assertEqual(b["hitbox_frames"], ["charge_0", "charge_1"])
        fl = {"idle": im, "bob": im, "flare": im}
        self.assertEqual(boxes.compute_frame_boxes(fl, animations=RIG_ANIMATIONS["flyer"])["hitbox_frames"], ["flare"])

    def test_parts_path_with_auto_legend(self):
        m, frames, meta = self._rig("knight_right", "humanoid")
        pmap, legend = parts.default_parts_map(m, "humanoid", "right")
        with tempfile.TemporaryDirectory() as td:
            ppath = os.path.join(td, "parts.png")
            parts.save_parts_map(pmap, ppath, legend)  # writes parts.json beside it
            plain = boxes.compute_frame_boxes(frames, master=m, animations=meta["animations"])
            auto = boxes.compute_frame_boxes(frames, master=m, parts_path=ppath, animations=meta["animations"])
            given = boxes.compute_frame_boxes(frames, master=m, parts_path=ppath, parts_legend=legend,
                                              animations=meta["animations"])
        self.assertEqual(auto, given)
        self.assertEqual(auto["hitbox_frames"], ["attack"])
        self.assertIsNone(auto["frames"]["windup"]["hitbox"])
        # Body-only hurtbox: exactly the bounds of the body parts (head + torso) on the frame, so the legs
        # and the front limb are left out and it is smaller than the full-sprite core box. (BC10's knight
        # carries its plumed helm out over the front arm, so the box is no longer narrower, only shorter.)
        arr = parts.parts_array(pmap)
        body_ids = {i for n, i in legend["name_to_id"].items() if n in boxes.BODY_PART_NAMES}
        on = np.isin(arr, list(body_ids)) & (np.asarray(frames["idle"].convert("RGBA"))[..., 3] > 0)
        ys, xs = np.nonzero(on)
        hb = auto["frames"]["idle"]["hurtbox"]
        self.assertEqual((hb["x"], hb["y"], hb["w"], hb["h"]),
                         (int(xs.min()), int(ys.min()), int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1)))
        core = plain["frames"]["idle"]["hurtbox"]
        self.assertLess(hb["w"] * hb["h"], core["w"] * core["h"])
        legs = np.isin(arr, [legend["name_to_id"][n] for n in ("leg_l", "leg_r")])
        self.assertLess(hb["y"] + hb["h"], int(np.nonzero(legs)[0].max()) + 1)
        limb = arr == legend["name_to_id"]["front_limb"]
        lx0 = int(np.flatnonzero(limb.any(axis=0))[0])
        hit = auto["frames"]["attack"]["hitbox"]
        self.assertGreaterEqual(hit["x"], lx0 - 1)

    def test_mech_parts_cannon_hitbox(self):
        m, frames, meta = self._rig("mech_right", "mech")
        pmap, legend = parts.default_parts_map(m, "mech", "right")
        with tempfile.TemporaryDirectory() as td:
            ppath = os.path.join(td, "parts.png")
            parts.save_parts_map(pmap, ppath)
            b = boxes.compute_frame_boxes(frames, master=m, parts_path=ppath, parts_legend=legend,
                                          animations=meta["animations"])
        arr = parts.parts_array(pmap)
        cannon = arr == legend["name_to_id"]["cannon"]
        cy = np.flatnonzero(cannon.any(axis=1))
        hit = b["frames"]["fire"]["hitbox"]
        self.assertGreaterEqual(hit["y"], int(cy[0]) - 2)
        self.assertLessEqual(hit["y"] + hit["h"], int(cy[-1]) + 3)
        self.assertIsNone(b["frames"]["windup"]["hitbox"])

    def test_mismatched_or_missing_parts_ignored(self):
        m, frames, meta = self._rig("knight_right", "humanoid")
        base = boxes.compute_frame_boxes(frames, master=m, animations=meta["animations"])
        with tempfile.TemporaryDirectory() as td:
            ppath = os.path.join(td, "small.png")
            Image.new("L", (4, 4), 4).save(ppath)
            legend = parts.make_legend({"torso": 4})
            b = boxes.compute_frame_boxes(frames, master=m, parts_path=ppath, parts_legend=legend,
                                          animations=meta["animations"])
            self.assertEqual(b, base)
            b = boxes.compute_frame_boxes(frames, master=m, parts_path=os.path.join(td, "nope.png"),
                                          animations=meta["animations"])
            self.assertEqual(b, base)

    def test_json_friendly(self):
        import json

        m, frames, meta = self._rig("knight_right", "humanoid")
        b = boxes.compute_frame_boxes(frames, master=m, animations=meta["animations"])
        self.assertEqual(json.loads(json.dumps(b)), b)

    def test_errors(self):
        with self.assertRaises(ValueError):
            boxes.compute_frame_boxes({})
        with self.assertRaises(ValueError):
            boxes.compute_frame_boxes({"idle": _rect((8, 8), (1, 1, 6, 6))}, facing="down")


class GodotSceneTests(unittest.TestCase):
    def _boxes(self):
        m = _master("knight_right")
        frames, meta = animate_image(m, "humanoid", facing="right")
        return m, frames, meta, boxes.compute_frame_boxes(frames, master=m, animations=meta["animations"])

    def test_scene_structure(self):
        _m, _frames, meta, b = self._boxes()
        text = boxes.build_godot_scene("hero-knight", "res://assets/hero.tres", b, meta["animations"])
        self.assertTrue(text.startswith("[gd_scene load_steps="))
        self.assertIn("format=3]", text.splitlines()[0])
        self.assertIn('[ext_resource type="SpriteFrames" path="res://assets/hero.tres" id="1_frames"]', text)
        self.assertIn('[node name="hero_knight" type="CharacterBody2D"]', text)
        for node in ('[node name="AnimatedSprite2D" type="AnimatedSprite2D" parent="."]',
                     '[node name="CollisionShape2D" type="CollisionShape2D" parent="."]',
                     '[node name="Hitbox" type="Area2D" parent="."]',
                     '[node name="CollisionShape2D" type="CollisionShape2D" parent="Hitbox"]',
                     '[node name="AnimationPlayer" type="AnimationPlayer" parent="."]'):
            self.assertIn(node, text)
        px, py = b["pivot"]
        self.assertIn(f"offset = Vector2({-px}, {-py})", text)
        self.assertIn("texture_filter = 1", text)
        self.assertIn("centered = false", text)
        self.assertIn('sprite_frames = ExtResource("1_frames")', text)
        hitbox_node = text.split('parent="Hitbox"]', 1)[1].split("[node", 1)[0]
        self.assertIn("disabled = true", hitbox_node)
        self.assertIn('NodePath("Hitbox/CollisionShape2D:disabled")', text)
        self.assertIn('"attack": SubResource("Animation_attack")', text)
        # Track keys: windup frame disabled, attack frame enabled, recover frame disabled (BC-T5d), end disabled.
        # T2/T5: the clip follows the attack's ticks (2, 1, 2 at 8 fps): keys at 0, 0.25, 0.375, length 0.625.
        attack = text.split('[sub_resource type="Animation" id="Animation_attack"]', 1)[1].split("[sub_resource", 1)[0]
        self.assertEqual(meta["animations"]["attack"], {"frames": ["windup", "attack", "recover"], "fps": 8,
                                                        "loop": False, "durations": [2, 1, 2]})
        self.assertIn("length = 0.625", attack)
        frame_track, hit_track = attack.split('NodePath("AnimatedSprite2D:frame")', 1)[1].split(
            'NodePath("Hitbox/CollisionShape2D:disabled")', 1)
        self.assertIn('"times": PackedFloat32Array(0, 0.25, 0.375)', frame_track)
        self.assertIn('"values": [0, 1, 2]', frame_track)
        self.assertIn('"times": PackedFloat32Array(0, 0.25, 0.375, 0.625)', hit_track)
        self.assertIn('"values": [true, false, true, true]', hit_track)
        self.assertIn('"update": 1', attack)
        # load_steps = resources + 1
        n_res = len(re.findall(r"^\[(ext|sub)_resource ", text, re.M))
        self.assertIn(f"load_steps={n_res + 1} ", text.splitlines()[0])
        # no hitbox-less animations get their own clip
        self.assertNotIn('id="Animation_walk"', text)

    def test_shape_positions_relative_to_pivot(self):
        _m, _frames, meta, b = self._boxes()
        text = boxes.build_godot_scene("hero", "res://hero.tres", b, meta["animations"])
        px, py = b["pivot"]
        bd = b["body"]
        body = text.split('[node name="CollisionShape2D" type="CollisionShape2D" parent="."]', 1)[1].split("[node", 1)[0]
        # BC13: the body shape is fitted to the feet (boxes["body"]) and its bottom edge is the feet line
        # (pivot y), so the node origin stands on the floor.
        self.assertIn(f"position = {boxes._vec(bd['x'] + bd['w'] / 2 - px, bd['y'] + bd['h'] / 2 - py)}", body)
        self.assertIn(f"size = {boxes._vec(bd['w'], bd['h'])}", text)
        self.assertEqual(bd["y"] + bd["h"], py)
        # Narrower than the whole figure: the feet, not the cape or the plume.
        self.assertLess(bd["w"], b["bounds"]["w"])
        hit = b["frames"]["attack"]["hitbox"]
        hnode = text.split('parent="Hitbox"]', 1)[1].split("[node", 1)[0]
        self.assertIn(f"position = {boxes._vec(hit['x'] + hit['w'] / 2 - px, hit['y'] + hit['h'] / 2 - py)}", hnode)

    def test_mech_fire_clip_and_fps(self):
        m = _master("mech_right")
        frames, meta = animate_image(m, "mech", facing="right")
        b = boxes.compute_frame_boxes(frames, master=m, animations=meta["animations"])
        anims = dict(meta["animations"])
        anims["fire"] = dict(anims["fire"], fps=4)
        text = boxes.build_godot_scene("mech", "res://mech.tres", b, anims)
        clip = text.split('id="Animation_fire"]', 1)[1].split("[sub_resource", 1)[0]
        # T2: windup, fire, recover held 2, 1, 2 ticks; at the overridden 4 fps a tick is 0.25 s
        self.assertEqual(anims["fire"]["durations"], [2, 1, 2])
        self.assertIn("length = 1.25", clip)
        hit_track = clip.split('NodePath("Hitbox/CollisionShape2D:disabled")', 1)[1]
        self.assertIn('"times": PackedFloat32Array(0, 0.5, 0.75, 1.25)', hit_track)
        self.assertIn('"values": [true, false, true, true]', hit_track)

    def test_inferred_animations_and_no_hitbox(self):
        im = _rect((16, 16), (2, 2, 14, 16))
        b = boxes.compute_frame_boxes({"idle": im, "walk_0": im, "walk_1": im})
        text = boxes.build_godot_scene("blob", "res://blob.tres", b, {})
        self.assertIn('"RESET": SubResource("Animation_RESET")', text)
        self.assertNotIn("Animation_walk", text)
        self.assertIn("disabled = true", text)

    def test_active_frame_without_hitbox_keeps_hitbox_disabled(self):
        # A frame listed in hitbox_frames but whose hitbox rect is missing (blank / empty attack
        # frame) must not switch the hitbox on over empty space.
        hit = {"x": 10, "y": 4, "w": 4, "h": 4}
        hurt = {"x": 2, "y": 2, "w": 8, "h": 12}
        b = {
            "pivot": [6, 16],
            "frame_size": [16, 16],
            "hitbox_frames": ["attack_0", "attack_1", "attack_2"],
            "frames": {
                "idle": {"hurtbox": hurt, "hitbox": None},
                "attack_0": {"hurtbox": hurt, "hitbox": hit},
                "attack_1": {"hurtbox": hurt, "hitbox": None},
                "attack_2": {},
            },
        }
        anims = {"idle": {"frames": ["idle"], "fps": 10, "loop": True},
                 "attack": {"frames": ["attack_0", "attack_1", "attack_2"], "fps": 10, "loop": False}}
        text = boxes.build_godot_scene("hero", "res://hero.tres", b, anims)
        clip = text.split('id="Animation_attack"]', 1)[1].split("[sub_resource", 1)[0]
        self.assertIn('"values": [false, true, true, true]', clip)
        # Every frame active-but-empty: the clip still exists but never enables the hitbox.
        b["frames"]["attack_0"] = {"hurtbox": hurt, "hitbox": None}
        text = boxes.build_godot_scene("hero", "res://hero.tres", b, anims)
        clip = text.split('id="Animation_attack"]', 1)[1].split("[sub_resource", 1)[0]
        self.assertIn('"values": [true, true, true, true]', clip)
        self.assertNotIn("false", clip.split('NodePath("Hitbox/CollisionShape2D:disabled")', 1)[1])

    def test_validation(self):
        _m, _frames, meta, b = self._boxes()
        for bad in ("", "  ", "a\nb", "a\x00b", "../evil", "a/b", "a\\b", ".hidden", "x" * 200, None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                boxes.build_godot_scene(bad, "res://a.tres", b, meta["animations"])
        for bad in ("/abs/a.tres", "res://", 'res://a".tres', "res://a\n.tres", "res://a\\b.tres", None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                boxes.build_godot_scene("hero", bad, b, meta["animations"])
        # BC13: a path relative to the scene (the default export form) and uid:// references are accepted.
        for ok in ("a.tres", "../frames/a.tres", "uid://abc"):
            self.assertIn(f'path="{ok}"', boxes.build_godot_scene("hero", ok, b, meta["animations"]))

    def test_export_writes_tscn(self):
        m, frames, meta, _b = self._boxes()
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "godot")
            r = boxes.export_godot_scene(frames, out, "hero", "res://assets/hero.tres", meta["animations"], master=m)
            self.assertEqual(r["tscn"], os.path.join(out, "hero.tscn"))
            self.assertTrue(os.path.isfile(r["tscn"]))
            # BC13: the report names the resolved scene kind, the feet-fitted body and every written file;
            # a character scene gets the shared mode8_actor.gd beside it (referenced relative to the scene).
            self.assertEqual(set(r), {"tscn", "kind", "pivot", "body", "hitbox_frames", "boxes", "actor_script",
                                      "files"})
            self.assertEqual(r["kind"], "character")
            self.assertEqual(r["pivot"], boxes.pivot_from_master(m))
            self.assertEqual(r["body"], r["boxes"]["body"])
            self.assertEqual(r["hitbox_frames"], ["attack"])
            self.assertEqual(r["actor_script"], os.path.join(out, "mode8_actor.gd"))
            self.assertEqual(r["files"], [r["tscn"], r["actor_script"]])
            self.assertTrue(os.path.isfile(r["actor_script"]))
            with open(r["tscn"], encoding="utf-8") as fh:
                self.assertEqual(fh.read(), boxes.build_godot_scene("hero", "res://assets/hero.tres", r["boxes"],
                                                                     meta["animations"], kind="character",
                                                                     actor_script_res_path="mode8_actor.gd"))
            plain = boxes.export_godot_scene(frames, os.path.join(td, "plain"), "hero", "hero.tres",
                                             meta["animations"], master=m, actor_script=False)
            self.assertIsNone(plain["actor_script"])
            self.assertEqual(plain["files"], [plain["tscn"]])
            with self.assertRaises(ValueError):
                boxes.export_godot_scene(frames, out, "../x", "res://a.tres", meta["animations"])
            self.assertFalse(os.path.exists(os.path.join(td, "x.tscn")))


def _godot_bin() -> str | None:
    found = shutil.which("godot") or shutil.which("godot4")
    if found:
        return found
    return "/usr/bin/godot" if os.path.isfile("/usr/bin/godot") else None


_CHECK_GD = """extends SceneTree
var inst
var n := 0
func _initialize():
\tvar ps = load("res://assets/hero.tscn")
\tinst = ps.instantiate()
\troot.add_child(inst)
func _process(_d):
\tn += 1
\tif n < 2:
\t\treturn false
\tvar cs = inst.get_node("Hitbox/CollisionShape2D")
\tvar ap = inst.get_node("AnimationPlayer")
\tvar spr = inst.get_node("AnimatedSprite2D")
\tprint("CHECK root=%s name=%s" % [inst.get_class(), inst.name])
\tprint("CHECK hitbox_area=%s" % inst.get_node("Hitbox").get_class())
\tprint("CHECK default_disabled=%s" % cs.disabled)
\tprint("CHECK frames=%s" % (spr.sprite_frames != null and spr.sprite_frames.has_animation("attack")))
\tap.play("attack")
\tap.seek(0.0, true)
\tprint("CHECK t0=%s" % cs.disabled)
\tap.seek(0.3, true)
\tprint("CHECK t1=%s frame=%d anim=%s" % [cs.disabled, spr.frame, spr.animation])
\tap.seek(0.5, true)
\tprint("CHECK t2=%s frame2=%d" % [cs.disabled, spr.frame])
\tap.seek(0.625, true)
\tprint("CHECK tend=%s" % cs.disabled)
\tquit(0)
\treturn true
"""


@unittest.skipUnless(_godot_bin(), "Godot 4 binary not installed")
class GodotHeadlessTests(unittest.TestCase):
    def test_scene_loads_and_toggles_hitbox(self):
        from mode8.export import export_sprites

        godot = _godot_bin()
        m = _master("knight_right")
        frames, meta = animate_image(m, "humanoid", facing="right")
        with tempfile.TemporaryDirectory() as proj:
            src = os.path.join(proj, "_src")
            os.makedirs(src)
            for n, im in frames.items():
                im.save(os.path.join(src, f"hero_{n}.png"))
            assets = os.path.join(proj, "assets")
            export_sprites(src, assets, name="hero", formats=["godot"], animations=meta["animations"])
            shutil.rmtree(src)
            boxes.export_godot_scene(frames, assets, "hero", "res://assets/hero.tres", meta["animations"], master=m)
            with open(os.path.join(proj, "project.godot"), "w", encoding="utf-8") as fh:
                fh.write('config_version=5\n\n[application]\nconfig/name="boxes_probe"\n')
            with open(os.path.join(proj, "check.gd"), "w", encoding="utf-8") as fh:
                fh.write(_CHECK_GD)
            env = dict(os.environ, HOME=proj, XDG_DATA_HOME=os.path.join(proj, ".data"),
                       XDG_CONFIG_HOME=os.path.join(proj, ".config"), XDG_CACHE_HOME=os.path.join(proj, ".cache"))
            outs = []
            for args in (["--import"], ["--script", "res://check.gd"]):
                p = subprocess.run([godot, "--headless", "--path", proj, *args], capture_output=True, text=True,
                                   env=env, timeout=180)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                outs.append(p.stdout + p.stderr)
        log = "\n".join(outs)
        for marker in ("ERROR", "Parse Error", "SCRIPT ERROR", "Failed loading", "Cannot open"):
            self.assertNotIn(marker, log, log)
        checks = dict(kv.split("=", 1) for line in log.splitlines() if line.startswith("CHECK ")
                      for kv in line[6:].split(" "))
        self.assertEqual(checks.get("root"), "CharacterBody2D", log)
        self.assertEqual(checks.get("name"), "hero")
        self.assertEqual(checks.get("hitbox_area"), "Area2D")
        self.assertEqual(checks.get("default_disabled"), "true")
        self.assertEqual(checks.get("frames"), "true")
        # T2 ticks (2, 1, 2 at 8 fps): windup 0-0.25 s, strike 0.25-0.375 s, recover 0.375-0.625 s
        self.assertEqual(checks.get("t0"), "true")      # windup
        self.assertEqual(checks.get("t1"), "false")     # active attack frame
        self.assertEqual(checks.get("frame"), "1")
        self.assertEqual(checks.get("anim"), "attack")
        self.assertEqual(checks.get("t2"), "true")      # recover carries no hitbox (BC-T5d)
        self.assertEqual(checks.get("frame2"), "2")
        self.assertEqual(checks.get("tend"), "true")


if __name__ == "__main__":
    unittest.main()
