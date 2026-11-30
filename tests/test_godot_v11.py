"""Godot 4 exports that load at any depth and play (quality round 1, track T5).

Pure-Python checks always run. The Godot checks build a real project with `mode8.godot_project`,
load every exported resource headlessly and render scenes with the OpenGL 3 renderer under Xvfb
(software GL); they are skipped with the reason when Godot 4 or xvfb-run is missing.

Regenerate the golden capture with ``MODE8_UPDATE_GOLDEN=1``.
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import unittest

import numpy as np
from PIL import Image, ImageOps, ImageSequence

from mode8 import godot_project as gp
from mode8.boxes import body_from_image, build_godot_scene, compute_frame_boxes, resolve_scene_kind
from mode8.errors import InputError
from mode8.export import export_sprites, gif_durations
from mode8.godot_paths import check_ref, godot_ref, normalize_prefix
from mode8.maps import emission_mask_image, flat_normal_share, normal_map_image
from mode8.recolor import export_palette_shader, recolor_sprites, sprite_colors
from mode8.verify import image_diff, verify_godot_render

HERE = os.path.dirname(os.path.abspath(__file__))
GODOT_DIR = os.path.join(HERE, "godot")
KNIGHT = os.path.join(GODOT_DIR, "fixtures", "knight")
SCONCE = os.path.join(GODOT_DIR, "fixtures", "sconce")
SCENES = os.path.join(GODOT_DIR, "scenes")
GOLDEN = os.path.join(GODOT_DIR, "golden")

RENDER_OK, RENDER_WHY = gp.render_support()
GODOT_OK = gp.find_godot() is not None
ALL_GODOT = ["godot", "godot_scene", "normal", "emission"]


def _tmp(test: unittest.TestCase) -> str:
    d = tempfile.mkdtemp(prefix="mode8_t5_")
    test.addCleanup(shutil.rmtree, d, True)
    return d


def _ext_paths(path: str) -> list[str]:
    with open(path, encoding="utf-8") as fh:
        return re.findall(r'\[ext_resource [^\]]*path="([^"]+)"', fh.read())


class GodotPathsTest(unittest.TestCase):
    def test_relative_is_default(self):
        self.assertIsNone(normalize_prefix(None))
        self.assertIsNone(normalize_prefix(""))
        self.assertIsNone(normalize_prefix("relative"))
        self.assertEqual(normalize_prefix("res://assets/"), "res://assets")
        self.assertEqual(normalize_prefix("res://"), "res:/")
        with self.assertRaises(InputError):
            normalize_prefix("assets")
        with self.assertRaises(InputError):
            normalize_prefix('res://a"b')

    def test_godot_ref(self):
        self.assertEqual(godot_ref("/x/out/a.png", referrer="/x/out/a.tres"), "a.png")
        self.assertEqual(godot_ref("/x/out/a.png", referrer="/x/out/sub/a.tres"), "../a.png")
        self.assertEqual(godot_ref("/x/out/a.png", referrer="/x/out/a.tres", prefix="res://"), "res://a.png")
        self.assertEqual(godot_ref("/x/out/s/a.png", referrer="/x/out/a.tres", prefix="res://g/", root="/x/out"),
                         "res://g/s/a.png")
        with self.assertRaises(InputError):
            godot_ref("/elsewhere/a.png", referrer="/x/out/a.tres", prefix="res://g", root="/x/out")

    def test_check_ref(self):
        for good in ("a.png", "../a.png", "res://a/b.png", "uid://abc"):
            self.assertEqual(check_ref(good, param="p"), good)
        for bad in ("", "/abs/a.png", "C:/a.png", "http://x/a.png", 'a"b.png', "a\\b.png", "a\nb.png", "res://"):
            with self.assertRaises(InputError, msg=bad):
                check_ref(bad, param="p")


class ExportFilesTest(unittest.TestCase):
    def test_every_godot_path_is_relative_by_default(self):
        out = _tmp(self)
        rep = export_sprites(KNIGHT, out, name="knight", formats=ALL_GODOT)
        self.assertEqual(rep["godot"]["atlas_res_path"], "knight_atlas.png")
        tres = [f for f in os.listdir(out) if f.endswith((".tres", ".tscn"))]
        self.assertEqual(sorted(tres), ["knight.tres", "knight.tscn", "knight_emission.tres", "knight_lit.tres",
                                        "knight_lit_frames.tres"])
        for f in tres:
            for p in _ext_paths(os.path.join(out, f)):
                self.assertFalse(p.startswith("res://"), f"{f}: {p}")
                self.assertTrue(os.path.isfile(os.path.join(out, p)), f"{f}: {p} missing")
        sw = export_palette_shader(sprite_colors([os.path.join(KNIGHT, "knight_idle.png")]),
                                   {"alt": "nes_cobalt_brick"}, out, name="knight", lightness_order=True)
        self.assertEqual(_ext_paths(sw["material"]), ["knight_palette_swap.gdshader", "knight_palettes.png"])

    def test_prefix_still_writes_absolute_paths(self):
        out = _tmp(self)
        export_sprites(KNIGHT, out, name="knight", formats=ALL_GODOT, godot_res_prefix="res://game/art")
        for f in ("knight.tres", "knight.tscn", "knight_lit.tres", "knight_lit_frames.tres", "knight_emission.tres"):
            for p in _ext_paths(os.path.join(out, f)):
                self.assertTrue(p.startswith("res://game/art/"), f"{f}: {p}")

    def test_spriteframes_are_crisp_everywhere(self):
        out = _tmp(self)
        export_sprites(KNIGHT, out, name="knight", formats=["godot", "normal"])
        for f in ("knight.tres", "knight_lit_frames.tres"):
            text = open(os.path.join(out, f), encoding="utf-8").read()
            self.assertIn('[sub_resource type="CanvasTexture" id="CanvasTexture_atlas"]', text)
            self.assertIn("texture_filter = 1", text)
            self.assertNotIn('atlas = ExtResource("1_atlas")', text)
        self.assertIn('normal_texture = ExtResource("2_normal")',
                      open(os.path.join(out, "knight_lit_frames.tres"), encoding="utf-8").read())


class SceneTest(unittest.TestCase):
    def _frames(self):
        return {os.path.splitext(f)[0][len("knight_"):]: Image.open(os.path.join(KNIGHT, f)).convert("RGBA")
                for f in sorted(os.listdir(KNIGHT))}

    def test_body_fits_the_feet(self):
        idle = Image.open(os.path.join(KNIGHT, "knight_idle.png")).convert("RGBA")
        body = body_from_image(idle)
        a = np.asarray(idle)[..., 3] >= 128
        bottom = np.flatnonzero(a[-2:].any(axis=0))
        foot_span = int(bottom[-1] - bottom[0] + 1)
        self.assertLessEqual(body["w"], foot_span + 2)
        self.assertGreaterEqual(body["x"], int(bottom[0]))
        self.assertLessEqual(body["x"] + body["w"], int(bottom[-1]) + 1)
        self.assertEqual(body["y"] + body["h"], int(np.flatnonzero(a.any(axis=1))[-1]) + 1)  # bottom = feet line
        # Narrower than the old whole-sprite box (cape, sword).
        ys, xs = np.nonzero(a)
        self.assertLess(body["w"], (xs.max() - xs.min() + 1) * 0.7)

    def test_scene_autoplays_and_has_actor_script(self):
        out = _tmp(self)
        rep = export_sprites(KNIGHT, out, name="knight", formats=["godot", "godot_scene"])
        sc = rep["godot_scene"]
        self.assertEqual(sc["kind"], "character")
        text = open(sc["tscn"], encoding="utf-8").read()
        self.assertIn('autoplay = "idle"', text)
        self.assertIn('[ext_resource type="Script" path="mode8_actor.gd" id="2_actor"]', text)
        self.assertIn('type="CharacterBody2D"', text)
        self.assertTrue(os.path.isfile(os.path.join(out, "mode8_actor.gd")))
        self.assertIn(f"size = Vector2({sc['body']['w']}, {sc['body']['h']})", text)
        rep2 = export_sprites(KNIGHT, _tmp(self), name="knight", formats=["godot_scene"], actor_script=False)
        self.assertNotIn("Script", open(rep2["godot_scene"]["tscn"], encoding="utf-8").read())

    def test_scene_kinds(self):
        self.assertEqual(resolve_scene_kind("auto", {"walk": {}}, []), "character")
        self.assertEqual(resolve_scene_kind("auto", {"hero_idle": {}}, []), "character")
        self.assertEqual(resolve_scene_kind("auto", {"flicker": {}}, ["flicker_0"]), "sprite")
        frames = self._frames()
        boxes = compute_frame_boxes(frames)
        anims = {"idle": {"frames": ["idle"], "fps": 4, "loop": True}}
        static = build_godot_scene("crate", "crate.tres", boxes, anims, kind="static")
        self.assertIn('[node name="crate" type="StaticBody2D"]', static)
        self.assertIn("RectangleShape2D_body", static)
        self.assertNotIn("Hitbox", static)
        sprite = build_godot_scene("banner", "banner.tres", boxes, anims, kind="sprite")
        self.assertIn('[node name="banner" type="Node2D"]', sprite)
        self.assertNotIn("CollisionShape2D", sprite)
        out = _tmp(self)
        rep = export_sprites(SCONCE, out, name="sconce", formats=["godot_scene", "emission"], emissive="flame")
        self.assertEqual(rep["godot_scene"]["kind"], "sprite")
        self.assertFalse(os.path.exists(os.path.join(out, "mode8_actor.gd")))
        self.assertIn('[node name="Emission" type="AnimatedSprite2D" parent="AnimatedSprite2D"]',
                      open(rep["godot_scene"]["tscn"], encoding="utf-8").read())
        with self.assertRaises(InputError):
            export_sprites(KNIGHT, out, name="knight", formats=["godot_scene"], scene_kind="tree")


class LightingMapsTest(unittest.TestCase):
    def test_normals_have_interior_relief(self):
        for f in ("knight_idle.png", "knight_walk_1.png"):
            im = Image.open(os.path.join(KNIGHT, f)).convert("RGBA")
            self.assertLess(flat_normal_share(normal_map_image(im)), 0.40, f)
            self.assertGreater(flat_normal_share(normal_map_image(im, bevel=2.5, relief=0)), 0.6, f)

    def test_emission_drops_specks_and_keeps_the_flame(self):
        # BC-T5b: `auto` only lights light sources; the knight has none (cloth, skin and trim never glow), not
        # even as specks below the minimum area.
        knight = Image.open(os.path.join(KNIGHT, "knight_idle.png")).convert("RGBA")
        self.assertEqual(int((np.asarray(emission_mask_image(knight, min_area=1))[..., 3] > 0).sum()), 0)
        self.assertEqual(int((np.asarray(emission_mask_image(knight))[..., 3] > 0).sum()), 0)
        # A lone glowing pixel is a speck: kept at min_area=1, dropped at the default minimum area.
        speck = np.zeros((8, 8, 4), np.uint8)
        speck[1:7, 1:7] = (60, 60, 72, 255)
        speck[3, 3, :3] = (57, 255, 20)
        speck = Image.fromarray(speck, "RGBA")
        self.assertEqual(int((np.asarray(emission_mask_image(speck, min_area=1))[..., 3] > 0).sum()), 1)
        self.assertEqual(int((np.asarray(emission_mask_image(speck))[..., 3] > 0).sum()), 0)
        sconce = Image.open(os.path.join(SCONCE, "sconce_flicker_0.png")).convert("RGBA")
        mask = np.asarray(emission_mask_image(sconce, emissive="flame"))[..., 3] > 0
        self.assertGreaterEqual(int(mask.sum()), 12)  # yellow tongue + white-hot core, not 3 px
        self.assertFalse(mask[10].any())  # the cool metal rim of the bowl does not glow

    def test_lit_frames_written(self):
        out = _tmp(self)
        rep = export_sprites(KNIGHT, out, name="knight", formats=["normal"])
        self.assertTrue(rep["maps"]["lit_frames"].endswith("knight_lit_frames.tres"))
        self.assertIn(rep["maps"]["lit_frames"], rep["files"])


class GifTest(unittest.TestCase):
    def test_durations_are_exact(self):
        self.assertEqual(gif_durations(4, 8), [120, 130, 130, 120])
        self.assertEqual(sum(gif_durations(12, 12)), 1000)
        self.assertEqual(gif_durations(1, 4), [250])

    def test_one_gif_per_animation(self):
        out = _tmp(self)
        rep = export_sprites(KNIGHT, out, name="knight", formats=["gif"], gif_transparent=True, gif_scale=2)
        g = rep["gif"]
        self.assertEqual(g["animation"], "idle")
        self.assertEqual(sorted(g["animations"]), ["attack", "hurt", "idle", "jump", "walk"])
        walk = Image.open(g["animations"]["walk"]["path"])
        frames = [np.asarray(f.convert("RGBA")) for f in ImageSequence.Iterator(walk)]
        self.assertEqual(len(frames), 4)
        self.assertEqual(walk.info.get("loop"), 0)
        for i, fr in enumerate(frames):
            src = np.asarray(Image.open(os.path.join(KNIGHT, f"knight_walk_{i}.png")).convert("RGBA"))
            op = src[..., 3] >= 128
            small = fr[::2, ::2]
            self.assertTrue((small[..., :3][op] == src[..., :3][op]).all())
            self.assertTrue((small[..., 3][~op] == 0).all())
        self.assertTrue(os.path.isfile(os.path.join(out, "knight.gif")))


@unittest.skipUnless(GODOT_OK, "Godot 4 is not installed (put `godot` on PATH or set GODOT_BIN)")
class GodotLoadTest(unittest.TestCase):
    def test_export_loads_at_three_depths_with_zero_errors(self):
        proj = _tmp(self)
        with open(os.path.join(proj, "project.godot"), "w", encoding="utf-8") as fh:  # a brand-new default project
            fh.write('config_version=5\n\n[application]\nconfig/name="default"\n')
        src = _tmp(self)
        export_sprites(KNIGHT, src, name="knight", formats=ALL_GODOT)
        export_palette_shader(sprite_colors([os.path.join(KNIGHT, "knight_idle.png")]), {"alt": "nes_cobalt_brick"},
                              src, name="knight", lightness_order=True)
        export_sprites(SCONCE, src, name="sconce", formats=ALL_GODOT, emissive="flame")
        for depth in ("a", "b/c", "d/e/f"):
            shutil.copytree(src, os.path.join(proj, depth))
        res = gp.load_check(proj)
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["failed"], [])
        self.assertTrue(res["ok"], res["log"][-10:])
        self.assertGreaterEqual(len(res["loaded"]), 3 * 14)


@unittest.skipUnless(RENDER_OK, RENDER_WHY or "rendering unavailable")
class GodotRenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="mode8_t5_render_")
        cls.proj = os.path.join(cls.root, "game")
        gp.write_project(cls.proj, "mode8_t5_harness")
        assets = os.path.join(cls.proj, "assets")
        cls.knight = export_sprites(KNIGHT, os.path.join(assets, "chars", "knight"), name="knight",
                                    formats=["godot", "godot_scene", "normal"])
        export_sprites(SCONCE, os.path.join(assets, "props", "sconce"), name="sconce",
                       formats=["godot", "godot_scene", "normal", "emission"], emissive="flame")
        swap = os.path.join(assets, "swap")
        os.makedirs(os.path.join(swap, "src"))
        idle = os.path.join(KNIGHT, "knight_idle.png")
        shutil.copy(idle, os.path.join(swap, "src", "knight_idle.png"))
        recolor_sprites([idle], swap, target_palette="nes_cobalt_brick")
        export_palette_shader(sprite_colors([idle]), {"alt": "nes_cobalt_brick"}, swap, name="knight",
                              lightness_order=True)
        os.makedirs(os.path.join(cls.proj, "scenes"))
        for f in os.listdir(SCENES):
            shutil.copy(os.path.join(SCENES, f), os.path.join(cls.proj, "scenes", f))
        cls.out = os.path.join(cls.root, "captures")
        cls.actors = gp.capture(cls.proj, "res://scenes/actors.tscn", {"actors_f30": 30, "actors_f100": 100}, cls.out)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)

    def _img(self, name):
        return np.asarray(Image.open(os.path.join(self.out, name + ".png")).convert("RGB")).astype(int)

    def test_actors_stand_face_and_attack(self):
        r = self.actors
        self.assertTrue(r["ok"], r["errors"] or r["log"][-10:])
        rep = r["report"]
        self.assertEqual(rep["on_floor"], [True, True, True, True])
        for y in rep["y"]:
            self.assertAlmostEqual(y, 150.0, delta=0.1)  # feet (node origin) on the floor top
        self.assertEqual(rep["anim"], ["idle", "idle", "walk", "idle"])  # attack returned to idle
        self.assertTrue(all(rep["playing"]))
        self.assertEqual(rep["flip"], [False, True, False, False])
        self.assertAlmostEqual(rep["body_x"][1], -rep["body_x"][0])  # body shape mirrored with the sprite
        self.assertIn("attack", rep["done"])
        # windup (frames 60-67 at 8 fps) keeps the hitbox off, the strike frame turns it on, then off.
        self.assertTrue(rep["hit_frames"])
        self.assertGreater(min(rep["hit_frames"]), 64)
        self.assertLess(max(rep["hit_frames"]), 80)

    def test_left_facing_is_an_exact_mirror_around_the_feet(self):
        img = Image.open(self.actors["files"]["actors_f100"]).convert("RGB")
        rep = self.actors["report"]
        x0, x1 = round(rep["x"][0]), round(rep["x"][1])
        right = img.crop((x0 - 17, 114, x0 + 15, 150))
        left = img.crop((x1 - 15, 114, x1 + 17, 150))
        self.assertTrue(np.array_equal(np.asarray(ImageOps.mirror(right)), np.asarray(left)))

    def test_capture_matches_golden(self):
        golden = os.path.join(GOLDEN, "actors_f100.png")
        shot = self.actors["files"]["actors_f100"]
        if os.environ.get("MODE8_UPDATE_GOLDEN"):
            os.makedirs(GOLDEN, exist_ok=True)
            shutil.copy(shot, golden)
        self.assertTrue(os.path.exists(golden), "golden missing: run with MODE8_UPDATE_GOLDEN=1")
        diff = image_diff(shot, golden, tolerance=8)
        self.assertTrue(diff["size_match"])
        self.assertLessEqual(diff["diff_pixels"], diff["total_pixels"] // 200, diff)

    def test_torch_flame_glows_over_the_dark_wall(self):
        img = self._img("actors_f30")
        flame = img[90:96, 154:166]  # sconce at (160, 110), pivot (6, 20): flame rows 1..9 of the sprite
        self.assertGreater(flame.max(), 230)
        # The instanced scene animates with no code: flicker (2 frames, 8 fps) shows frame 0 at f30, 1 at f100.
        later = self._img("actors_f100")
        self.assertFalse(np.array_equal(img[90:110, 154:166], later[90:110, 154:166]))

    def test_palette_swap_shader_equals_baked_recolor(self):
        r = gp.capture(self.proj, "res://scenes/swap.tscn", {"swap": 5}, self.out, do_import=False)
        self.assertTrue(r["ok"], r["errors"])
        img = self._img("swap")
        for row in range(2):
            y = 8 + row * 88
            baked = img[y:y + 72, 8:72]
            self.assertGreater(len(np.unique(baked.reshape(-1, 3), axis=0)), 4)
            for x in (88, 168):  # nearest and linear filtering
                diff = int((np.abs(img[y:y + 72, x:x + 64] - baked).sum(-1) > 3).sum())
                self.assertEqual(diff, 0, f"row {row} col {x}: {diff} px differ")

    def test_lit_frames_respond_to_light_direction(self):
        left = gp.capture(self.proj, "res://scenes/lit.tscn", {"lit_left": 5}, self.out, do_import=False)
        right = gp.capture(self.proj, "res://scenes/lit.tscn", {"lit_right": 5}, self.out, do_import=False,
                           extra_args=["--right"])
        self.assertTrue(left["ok"] and right["ok"], left["errors"] + right["errors"])
        a, b = self._img("lit_left"), self._img("lit_right")
        unlit = np.abs(a[84:120, 83:115] - b[84:120, 83:115]).mean()
        lit = np.abs(a[84:120, 203:235] - b[84:120, 203:235]).mean()
        self.assertGreater(lit, 2.0 * unlit)
        self.assertGreater(lit, 10.0)

    def test_verify_render_gate(self):
        shot = self.actors["files"]["actors_f100"]
        good = verify_godot_render(self.proj, "res://scenes/actors.tscn", frame=100, golden=shot,
                                   out_dir=os.path.join(self.root, "verify"))
        self.assertTrue(good["pass"], good)
        self.assertEqual(good["diff_pixels"], 0)
        other = self.actors["files"]["actors_f30"]
        bad = verify_godot_render(self.proj, "res://scenes/actors.tscn", frame=100, golden=other,
                                  out_dir=os.path.join(self.root, "verify"))
        self.assertFalse(bad["pass"])
        self.assertGreater(bad["diff_pixels"], 0)


@unittest.skipUnless(RENDER_OK, RENDER_WHY or "rendering unavailable")
class DefaultProjectCrispTest(unittest.TestCase):
    def test_spriteframes_render_crisp_in_a_default_project(self):
        proj = _tmp(self)
        with open(os.path.join(proj, "project.godot"), "w", encoding="utf-8") as fh:
            fh.write('config_version=5\n\n[application]\nconfig/name="default"\n')
        export_sprites(KNIGHT, os.path.join(proj, "deep", "er", "knight"), name="knight", formats=["godot"])
        os.makedirs(os.path.join(proj, "scenes"))
        for f in ("crisp.gd", "crisp.tscn"):
            shutil.copy(os.path.join(SCENES, f), os.path.join(proj, "scenes", f))
        r = gp.capture(proj, "res://scenes/crisp.tscn", {"crisp": 5}, os.path.join(proj, "out"))
        self.assertTrue(r["ok"], r["errors"])
        img = np.asarray(Image.open(r["files"]["crisp"]).convert("RGB"))
        h, w = img.shape[:2]
        cx, cy = w // 2, h // 2
        frames_side = img[cy - 80:cy + 80, cx - 96 - 70:cx - 96 + 70].reshape(-1, 3)
        png_side = img[cy - 80:cy + 80, cx + 96 - 70:cx + 96 + 70].reshape(-1, 3)
        src = np.asarray(Image.open(os.path.join(KNIGHT, "knight_idle.png")).convert("RGBA"))
        palette = len(np.unique(src[src[..., 3] >= 128][:, :3], axis=0))
        self.assertGreaterEqual(len(np.unique(frames_side, axis=0)), palette)  # the sprite is in the crop
        self.assertLessEqual(len(np.unique(frames_side, axis=0)), palette + 1)  # + the clear color
        self.assertGreater(len(np.unique(png_side, axis=0)), 4 * palette)  # the bare PNG blurs


if __name__ == "__main__":
    unittest.main()
