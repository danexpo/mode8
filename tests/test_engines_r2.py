"""Round 2, track T5 (engines; wave A): recolor by hue and neutrality, light-source emission, the body
fit, atlas extrude / power-of-two, per-frame ticks in every format, Unity clips, the LOVE runtime,
box overrides, project exports, the starter-art manifest, and one real capture per engine.

The captures render the same two knight frames at 2x on a 160x120 canvas in Godot 4 (``xvfb-run``),
PixiJS 8 (WebGL) and Phaser 3 (canvas) in headless Chromium, and each must equal, pixel for pixel,
both the composition computed from the source frames and the golden
``tests/godot/golden/engines_knight_x2.png`` (``MODE8_UPDATE_GOLDEN=1`` rewrites it). They skip when
Godot, Chromium or the pinned engine bundles (``npm ci`` in ``tests/conformance``) are missing.
"""
from __future__ import annotations

import base64
import functools
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from mode8 import godot_project as gp  # noqa: E402
from mode8 import recolor  # noqa: E402
from mode8.boxes import (apply_box_overrides, body_from_image, compute_frame_boxes, pivot_from_master,  # noqa: E402
                         torso_column)
from mode8.drafts import make_draft_image  # noqa: E402
from mode8.errors import InputError, NotFoundError  # noqa: E402
from mode8.export import (export_sprites, frame_ticks, gif_durations, pack_atlas,  # noqa: E402
                          resolve_project_export)
from mode8.maps import emission_mask_image, light_source_report  # noqa: E402
from mode8.pixelize import srgb_to_oklab  # noqa: E402

FIX = HERE / "godot" / "fixtures"
KNIGHT = FIX / "knight"
GOLDEN = HERE / "godot" / "golden"
PALETTES = sorted(p.stem for p in (HERE.parent / "mode8" / "palettes").glob("*.gpl"))
NODE_MODULES = HERE / "conformance" / "node_modules"
BUNDLES = {"pixi.min.js": NODE_MODULES / "pixi.js" / "dist" / "pixi.min.js",
           "phaser.min.js": NODE_MODULES / "phaser" / "dist" / "phaser.min.js"}


def _L(c) -> float:
    return float(srgb_to_oklab(np.array([c], dtype=float))[0, 0])


def _counts(im: Image.Image) -> dict:
    a = np.asarray(im.convert("RGBA"))
    cols, cnt = np.unique(a[a[..., 3] >= 128][:, :3], axis=0, return_counts=True)
    return {tuple(int(v) for v in c): int(n) for c, n in zip(cols, cnt)}


def _knights() -> dict[str, Image.Image]:
    return {"starter hero": Image.open(FIX / "hero_master.png").convert("RGBA"),
            "generated knight": Image.open(FIX / "gen_knight.png").convert("RGBA"),
            "blockout knight": make_draft_image("knight_right")}


# --------------------------------------------------------------------------- T5-2 recolor


class RecolorByHueAndNeutralityTest(unittest.TestCase):
    def test_color_families_keep_tinted_steel_apart_from_a_saturated_cloak(self):
        src = recolor.sprite_colors([FIX / "hero_master.png"])
        fams = recolor.color_families(src)
        steel = {(0x4a, 0x4e, 0x67), (0x6b, 0x74, 0x8b), (0x93, 0x9f, 0xb1)}
        cloak = {(0x1d, 0x43, 0x8c), (0x23, 0x70, 0xbd), (0x50, 0xa7, 0xe2)}
        fam_of = {c: k for k, f in enumerate(fams) for c in f}
        self.assertEqual(len({fam_of[c] for c in steel}), 1)
        self.assertEqual(len({fam_of[c] for c in cloak}), 1)
        self.assertNotEqual(fam_of[next(iter(steel))], fam_of[next(iter(cloak))])
        self.assertEqual(fam_of[next(iter(steel))], 0)  # the most neutral family comes first

    def test_metal_stays_on_the_metal_ramp_on_every_palette(self):
        for label, im in _knights().items():
            cnt = _counts(im)
            src = recolor.sprite_colors([im])
            for pal in PALETTES:
                with self.subTest(sprite=label, palette=pal):
                    plan = recolor.recolor_plan(src, pal)
                    m, metal = plan["mapping"], plan["families"][0]
                    neutral = recolor._neutral_ramps(pal, plan["ramps"])
                    dst = [tuple(int(v) for v in c) for c in recolor._as_colors(pal) if tuple(c) != (0, 0, 0)]
                    allowed = recolor._shared_darks(pal, dst)
                    if neutral:
                        allowed |= {c for j in neutral for c in plan["ramps"][j]}
                    else:
                        allowed |= set(min(plan["ramps"], key=lambda r: recolor._signature(r)[0]))
                    self.assertTrue(all(m[c] in allowed for c in metal), (pal, metal, m))
                    if pal != "nes_cobalt_brick":  # its declared metal ramp is cobalt blue by design
                        def chroma(cols):
                            tot = sum(cnt.get(c, 0) for c in cols) or 1
                            return sum(cnt.get(c, 0) * float(recolor._lch([m[c]])[1][0]) for c in cols) / tot
                        others = [c for f in plan["families"][1:] for c in f]
                        if others:
                            self.assertLessEqual(chroma(metal), chroma(others) + 0.01)

    def test_value_order_within_materials_and_bounded_across(self):
        for label, im in _knights().items():
            src = recolor.sprite_colors([im])
            for pal in PALETTES:
                with self.subTest(sprite=label, palette=pal):
                    plan = recolor.recolor_plan(src, pal)
                    m = plan["mapping"]
                    fam_of = {c: k for k, f in enumerate(plan["families"]) for c in f}
                    for a in src:
                        for b in src:
                            if _L(a) < _L(b) - 1e-9:
                                inv = _L(m[a]) - _L(m[b])
                                if fam_of[a] == fam_of[b]:
                                    self.assertLessEqual(inv, 1e-9)
                                else:
                                    self.assertLessEqual(inv, recolor.MAX_INVERSION + 1e-9)

    def test_a_palette_name_path_and_color_list_map_identically(self):
        src = recolor.sprite_colors([FIX / "hero_master.png"])
        from mode8.pixelize import resolve_palette
        for pal in ("nes_bone_knight", "cozy_pastel_rpg", "vibrant_16"):
            by_name = recolor.auto_color_map(src, pal)
            self.assertEqual(by_name, recolor.auto_color_map(src, resolve_palette(pal)))
            self.assertEqual(by_name, recolor.auto_color_map(src, recolor._as_colors(pal)))

    def test_shader_rows_equal_the_baked_recolor(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        master = FIX / "hero_master.png"
        res = recolor.recolor_sprites(str(master), str(tmp / "png"), target_palette="nes_bone_knight")
        sh = recolor.export_palette_shader(recolor.sprite_colors([str(master)]), {"bone": "nes_bone_knight"},
                                           str(tmp / "sh"), lightness_order=True)
        self.assertEqual(sh["mappings"]["bone"], res["mapping"])
        self.assertEqual(res["off_palette_pixels"], 0)


# --------------------------------------------------------------------------- T5-3 emission + body


class EmissionLightSourcesTest(unittest.TestCase):
    CLOAK = [(0x1d, 0x43, 0x8c), (0x23, 0x70, 0xbd), (0x50, 0xa7, 0xe2)]

    def test_knight_cloak_never_glows_on_any_palette(self):
        hero = Image.open(FIX / "hero_master.png").convert("RGBA")
        a = np.asarray(hero)
        cloak = np.zeros(a.shape[:2], bool)
        for c in self.CLOAK:
            cloak |= (a[..., :3] == c).all(-1) & (a[..., 3] > 0)
        self.assertGreater(int(cloak.sum()), 300)
        src = recolor.sprite_colors([hero])
        for pal in [None] + PALETTES:
            with self.subTest(palette=pal):
                im = hero if pal is None else recolor.apply_color_map(hero, recolor.auto_color_map(src, pal))
                glow = np.asarray(emission_mask_image(im))[..., 3] > 0
                self.assertEqual(int((glow & cloak).sum()), 0)
        gen = Image.open(FIX / "gen_knight.png").convert("RGBA")
        self.assertEqual(int((np.asarray(emission_mask_image(gen))[..., 3] > 0).sum()), 0)

    def test_flames_lamps_and_neon_still_glow(self):
        # A torch: flame (bright core, darker tongue) at the top of a dark handle, on transparency.
        a = np.zeros((20, 10, 4), np.uint8)
        a[10:20, 4:6] = (90, 60, 40, 255)
        a[2:10, 2:8] = (200, 60, 20, 255)
        a[4:9, 3:7] = (250, 150, 30, 255)
        a[5:8, 4:6] = (255, 230, 120, 255)
        torch = np.asarray(emission_mask_image(Image.fromarray(a, "RGBA")))[..., 3] > 0
        self.assertTrue(torch[5:8, 4:6].all())
        self.assertFalse(torch[10:, :].any())
        # A cyan lamp set into a dark panel, and a hot-pink neon tube on a wall.
        b = np.zeros((16, 16, 4), np.uint8)
        b[..., :] = (40, 44, 60, 255)
        b[6:10, 6:10] = (48, 236, 240, 255)
        b[2, 2:14] = (240, 52, 152, 255)
        b[3, 2:14] = (240, 52, 152, 255)
        lit = np.asarray(emission_mask_image(Image.fromarray(b, "RGBA")))[..., 3] > 0
        self.assertTrue(lit[6:10, 6:10].all())
        self.assertTrue(lit[2:4, 2:14].all())

    def test_a_lit_highlight_on_a_larger_surface_is_not_a_light(self):
        # A red cloth panel shaded from the top-left: its bright rim is a highlight, not a lamp.
        a = np.zeros((24, 24, 4), np.uint8)
        a[2:22, 2:22] = (134, 16, 31, 255)
        a[2:22, 2:12] = (194, 40, 35, 255)
        a[2:6, 2:8] = (226, 104, 71, 255)
        im = Image.fromarray(a, "RGBA")
        self.assertFalse((np.asarray(emission_mask_image(im))[..., 3] > 0).any())
        comp = np.zeros(a.shape[:2], bool)
        comp[2:6, 2:8] = True
        rep = light_source_report(a, comp)
        self.assertGreaterEqual(rep["surface_ratio"], 3.5)
        self.assertFalse(rep["light"])


def _wide_stance(w: int = 64, h: int = 72) -> Image.Image:
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    body, out, cx = (90, 96, 120, 255), (20, 20, 30, 255), w // 2
    d.polygon([(cx - 6, 40), (cx - 2, 40), (14, h - 4), (6, h - 4)], fill=body, outline=out)
    d.polygon([(cx + 2, 40), (cx + 6, 40), (w - 6, h - 4), (w - 14, h - 4)], fill=body, outline=out)
    d.rectangle([4, h - 5, 16, h - 1], fill=body, outline=out)
    d.rectangle([w - 17, h - 5, w - 5, h - 1], fill=body, outline=out)
    d.rectangle([cx - 8, 18, cx + 7, 44], fill=(150, 60, 60, 255), outline=out)
    d.ellipse([cx - 6, 4, cx + 5, 18], fill=(220, 180, 150, 255), outline=out)
    d.rectangle([cx + 8, 22, cx + 24, 25], fill=(200, 200, 210, 255), outline=out)  # an arm holding a sword out
    return im


class BodyFitTest(unittest.TestCase):
    def _foot_span(self, im):
        a = np.asarray(im)[..., 3] >= 128
        y1 = int(np.flatnonzero(a.any(axis=1))[-1]) + 1
        cols = np.flatnonzero(a[y1 - 2:y1].any(axis=0))
        return int(cols[0]), int(cols[-1]) + 1, y1

    def test_wide_stance_body_sits_under_the_torso_within_the_foot_span(self):
        im = _wide_stance()
        body = body_from_image(im)
        lo, hi, y1 = self._foot_span(im)
        t0, t1 = torso_column(im)
        self.assertGreaterEqual(body["x"], lo - 2)
        self.assertLessEqual(body["x"] + body["w"], hi + 2)
        self.assertLessEqual(body["w"], hi - lo + 2)
        centre = body["x"] + body["w"] / 2
        self.assertLessEqual(abs(centre - (t0 + t1) / 2), 1.0)  # centred on the torso, not on one foot
        self.assertGreaterEqual(body["x"], t0)
        self.assertLessEqual(body["x"] + body["w"], t1)
        self.assertEqual(body["y"] + body["h"], y1)

    def test_quadruped_and_knight_bodies_span_their_support(self):
        wolf = make_draft_image("quadruped_right")
        body = body_from_image(wolf)
        lo, hi, _ = self._foot_span(wolf)
        self.assertGreater(body["w"], (hi - lo) * 0.6)  # between the paws, not on one paw
        knight = make_draft_image("knight_right")
        kb = body_from_image(knight)
        t0, t1 = torso_column(knight)
        self.assertLessEqual(abs(kb["x"] + kb["w"] / 2 - (t0 + t1) / 2), 2.0)


# --------------------------------------------------------------------------- T5-4 atlas, ticks, engines


def _knight_frames() -> dict[str, Image.Image]:
    return {p.stem[len("knight_"):]: Image.open(p).convert("RGBA") for p in sorted(KNIGHT.glob("knight_*.png"))}


TICKED = {"idle": {"frames": ["idle"], "fps": 4},
          "walk": {"frames": ["walk_0", "walk_1", "walk_2", "walk_3"], "fps": 8},
          "attack": {"frames": ["windup", "attack", "hurt"], "fps": 8, "loop": False, "durations": [2, 1, 3]}}


class AtlasExtrudeTest(unittest.TestCase):
    def test_extrude_repeats_edges_outside_unchanged_rects(self):
        frames = _knight_frames()
        plain, pm = pack_atlas(frames, padding=1)
        ext, em = pack_atlas(frames, padding=1, extrude=2, power_of_two=True)
        self.assertEqual(em["meta"]["extrude"], 2)
        self.assertTrue(em["meta"]["power_of_two"])
        self.assertNotIn("extrude", pm["meta"])
        w, h = em["meta"]["size"]["w"], em["meta"]["size"]["h"]
        self.assertEqual(w & (w - 1), 0)
        self.assertEqual(h & (h - 1), 0)
        a = np.asarray(ext)
        for name, im in frames.items():
            fr = em["frames"][name]["frame"]
            x, y, fw, fh = fr["x"], fr["y"], fr["w"], fr["h"]
            src = np.asarray(im)
            np.testing.assert_array_equal(a[y:y + fh, x:x + fw], src)
            np.testing.assert_array_equal(a[y - 2, x:x + fw], src[0])
            np.testing.assert_array_equal(a[y + fh + 1, x:x + fw], src[-1])
            np.testing.assert_array_equal(a[y:y + fh, x - 1], src[:, 0])
        with self.assertRaises(InputError):
            pack_atlas(frames, extrude=99)
        with self.assertRaises(InputError):
            pack_atlas(frames, power_of_two="yes")

    def test_export_extrudes_the_lighting_atlases_too(self):
        out = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, out, True)
        res = export_sprites(str(KNIGHT), str(out), name="knight", formats=["atlas", "normal"], extrude=1)
        meta = json.loads(Path(res["atlas"]["json"]).read_text())
        fr = meta["frames"]["idle"]["frame"]
        n = np.asarray(Image.open(res["maps"]["normal_atlas"]))
        np.testing.assert_array_equal(n[fr["y"] - 1, fr["x"]:fr["x"] + fr["w"]], n[fr["y"], fr["x"]:fr["x"] + fr["w"]])
        self.assertEqual(res["atlas"]["extrude"], 1)


class FrameTicksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = Path(tempfile.mkdtemp())
        cls.res = export_sprites(str(KNIGHT), str(cls.out), name="knight", animations=TICKED,
                                 formats=["atlas", "godot", "gif", "godot_scene", "pixi", "phaser", "love2d", "css",
                                          "unity"])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.out, ignore_errors=True)

    def test_ticks_reach_every_format(self):
        res, out = self.res, self.out
        self.assertEqual(res["animations"]["attack"]["durations"], [2, 1, 3])
        self.assertNotIn("durations", res["animations"]["walk"])
        meta = json.loads((out / "knight_atlas.json").read_text())
        self.assertEqual([meta["frames"][f]["duration"] for f in ("windup", "attack", "hurt")], [250, 125, 375])
        tres = (out / "knight.tres").read_text()
        block = tres[tres.index('&"attack"') - 600:tres.index('&"attack"')]
        self.assertEqual(re.findall(r'"duration": ([0-9.]+)', block)[-3:], ["2.0", "1.0", "3.0"])
        with Image.open(out / "knight_attack.gif") as gif:
            got = []
            for i in range(gif.n_frames):
                gif.seek(i)
                got.append(gif.info["duration"])
        self.assertEqual(got, gif_durations(3, 8, [2, 1, 3]))
        self.assertEqual(got, [250, 130, 370])
        phaser = json.loads((out / "knight_phaser_anims.json").read_text())
        atk = next(a for a in phaser["anims"] if a["key"] == "knight_attack")
        self.assertEqual([f.get("duration", 0) for f in atk["frames"]], [125, 0, 250])
        pixi = json.loads((out / "knight_pixi.json").read_text())
        self.assertEqual(pixi["meta"]["mode8"]["animations"]["attack"]["durations"], [2, 1, 3])
        self.assertNotIn("durations", pixi["meta"]["mode8"]["animations"]["walk"])
        self.assertIn("durations = { 2, 1, 3 }", (out / "knight.lua").read_text())
        css = (out / "knight.css").read_text()
        self.assertIn("animation-duration: 750ms;", css)
        self.assertRegex(css, r"33\.3+%")  # the attack frame starts after 2 of 6 ticks
        scene = (out / "knight.tscn").read_text()
        self.assertIn('"times": PackedFloat32Array(0, 0.25, 0.375)', scene)
        self.assertEqual(frame_ticks(TICKED["attack"]), [2, 1, 3])

    def test_bad_durations_are_input_errors(self):
        for bad in ([1, 2], [0, 1, 1], [1.5, 1, 1], "2,1,1"):
            with self.subTest(durations=bad):
                with self.assertRaises(InputError):
                    export_sprites(str(KNIGHT), str(self.out / "bad"), name="knight",
                                   animations={"attack": {"frames": ["windup", "attack", "hurt"], "durations": bad}})

    def test_unity_clips_and_controller_reference_the_sliced_sprites(self):
        u = self.res["unity"]
        meta = (self.out / "knight_atlas.png.meta").read_text()
        tex_guid = re.search(r"^guid: ([0-9a-f]{32})$", meta, re.M).group(1)
        ids = {n: int(i) for i, n in re.findall(r"213: (-?\d+)\n    second: (\S+)", meta)}
        self.assertEqual(set(u["clips"]), set(TICKED))
        clip = Path(u["clips"]["attack"]["path"]).read_text()
        self.assertTrue(clip.startswith("%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n--- !u!74 &7400000\n"))
        keys = re.findall(r"- time: ([0-9.]+)\n      value: \{fileID: (-?\d+), guid: ([0-9a-f]+), type: 3\}", clip)
        self.assertEqual([float(t) for t, _, _ in keys], [0, 0.25, 0.375, 0.75])
        self.assertEqual([int(i) for _, i, _ in keys], [ids["windup"], ids["attack"], ids["hurt"], ids["hurt"]])
        self.assertTrue(all(g == tex_guid for _, _, g in keys))
        self.assertIn("m_StopTime: 0.75", clip)
        self.assertIn("m_LoopTime: 0", clip)
        self.assertIn("m_LoopTime: 1", Path(u["clips"]["walk"]["path"]).read_text())
        self.assertIn("attribute: m_Sprite", clip)
        clip_meta = Path(u["clips"]["attack"]["path"] + ".meta").read_text()
        self.assertIn(f"guid: {u['clips']['attack']['guid']}", clip_meta)
        self.assertIn("mainObjectFileID: 7400000", clip_meta)
        ctl = Path(u["controller"]).read_text()
        for a, spec in u["clips"].items():
            self.assertIn(f"m_Motion: {{fileID: 7400000, guid: {spec['guid']}, type: 2}}", ctl)
        default = re.search(r"m_DefaultState: \{fileID: (\d+)\}", ctl).group(1)
        self.assertRegex(ctl, rf"--- !u!1102 &{default}\nAnimatorState:\n(.*\n){{5}}  m_Name: idle")
        self.assertIn("mainObjectFileID: 9100000", Path(u["controller"] + ".meta").read_text())
        # Deterministic: a second export writes the same clip bytes.
        again = export_sprites(str(KNIGHT), str(self.out / "again"), name="knight", animations=TICKED,
                               formats=["unity"])
        self.assertEqual(Path(again["unity"]["clips"]["walk"]["path"]).read_text(),
                         Path(u["clips"]["walk"]["path"]).read_text())

    def test_love_runtime_plays_ticks_and_draws_at_the_feet(self):
        lua = shutil.which("luajit") or shutil.which("lua5.1") or shutil.which("lua5.4") or shutil.which("lua")
        if not lua:
            self.skipTest("no Lua interpreter")
        self.assertTrue((self.out / "mode8_sprite.lua").is_file())
        stub = self.out / "stub_love.lua"
        stub.write_text(LOVE_STUB, encoding="utf-8")
        run = subprocess.run([lua, str(stub), str(self.out)], capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        lines = dict(line.split("\t", 1) for line in run.stdout.strip().splitlines())
        self.assertEqual(lines["default"], "idle")
        self.assertEqual(lines["attack"], "windup,windup,attack,hurt,hurt,hurt,hurt!,hurt!")  # 2+1+3 ticks at 8 fps
        self.assertEqual(lines["walk"], "walk_0,walk_1,walk_2,walk_3,walk_0,walk_1")
        px, py = pivot_from_master(_knight_frames()["idle"])
        # six 1/8 s steps through walk (8 fps) leave walk_2 showing when the actor draws
        quad = json.loads((self.out / "knight_atlas.json").read_text())["frames"]["walk_2"]["frame"]
        self.assertEqual(lines["draw"].split("\t"),
                         [str(quad["x"]), str(quad["y"]), str(quad["w"]), str(quad["h"]), "100", "51", "-4", "4",
                          str(px), str(py), "nearest/nearest"])


LOVE_STUB = r"""
local draws = {}
love = {
  filesystem = { load = function(p) return loadfile(p) end },
  graphics = {
    newImage = function(p) local f = assert(io.open(p, "rb")); f:close()
      return { setFilter = function(self, a, b) self.filter = a .. "/" .. b end } end,
    newQuad = function(x, y, w, h) return { x = x, y = y, w = w, h = h } end,
    draw = function(img, q, x, y, r, sx, sy, ox, oy)
      draws[#draws + 1] = { q = q, x = x, y = y, sx = sx, sy = sy, ox = ox, oy = oy, filter = img.filter } end,
  },
}
package.path = arg[1] .. "/?.lua;" .. package.path
local Mode8 = require("mode8_sprite")
local hero = Mode8.load(arg[1] .. "/knight.lua")
local a = hero:newActor()
print("default\t" .. a.name)
a:play("attack")
local seq = {}
for i = 1, 8 do seq[#seq + 1] = a:frame() .. (a.finished and "!" or ""); a:update(1 / 8) end
print("attack\t" .. table.concat(seq, ","))
a:play("walk"); seq = {}
for i = 1, 6 do seq[#seq + 1] = a:frame(); a:update(1 / 8) end
print("walk\t" .. table.concat(seq, ","))
a.flip = true; a:draw(100.4, 50.6, 4)
local d = draws[1]
print(string.format("draw\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%s", d.q.x, d.q.y, d.q.w, d.q.h, d.x, d.y, d.sx, d.sy,
  d.ox, d.oy, d.filter))
"""


class BoxesTest(unittest.TestCase):
    def test_recover_frames_carry_no_hitbox(self):
        frames = _knight_frames()
        frames["recover"] = frames["windup"]
        b = compute_frame_boxes(frames, animations={"attack": {"frames": ["windup", "attack", "recover"]}})
        self.assertEqual(b["hitbox_frames"], ["attack"])

    def test_overrides_replace_remove_and_validate(self):
        frames = _knight_frames()
        b = compute_frame_boxes(frames, animations={"attack": {"frames": ["windup", "attack"]}})
        w, h = b["frame_size"]
        ov = {"schema": "mode8.boxes/1", "body": {"x": 4, "y": 4, "w": 10, "h": h - 4},
              "frames": {"attack": {"hitbox": None}, "hurt": {"hitbox": {"x": 0, "y": 0, "w": 3, "h": 3}}}}
        out = apply_box_overrides(b, ov)
        self.assertEqual(out["body"], {"x": 4, "y": 4, "w": 10, "h": h - 4})
        self.assertIsNone(out["frames"]["attack"]["hitbox"])
        self.assertEqual(out["hitbox_frames"], ["hurt"])
        self.assertEqual(b["hitbox_frames"], ["attack"])  # the input is untouched
        for bad in ({"frames": {"nope": {}}}, {"body": {"x": 0, "y": 0, "w": w + 1, "h": 1}},
                    {"frames": {"idle": {"body": None}}}, {"schema": "other"}):
            with self.subTest(bad=bad):
                with self.assertRaises(InputError):
                    apply_box_overrides(b, bad)
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "boxes.json").write_text(json.dumps(ov))
        res = export_sprites(str(KNIGHT), str(tmp / "o"), name="knight", formats=["godot_scene"],
                             box_overrides=str(tmp / "boxes.json"))
        self.assertEqual(res["godot_scene"]["body"], ov["body"])
        self.assertEqual(res["godot_scene"]["hitbox_frames"], ["hurt"])


class ProjectExportTest(unittest.TestCase):
    """A small project in the starter layout, built by hand so the test does not depend on other tracks'
    starter art: a hero with frames, recorded timing (ticks) and boxes.json, a coin prop, a Godot folder."""

    @classmethod
    def setUpClass(cls):
        from mode8.export import export_project_asset

        cls.tmp = Path(tempfile.mkdtemp())
        root = cls.root = cls.tmp / "game"
        hero = root / "assets" / "hero"
        (hero / "frames").mkdir(parents=True)
        frames = _knight_frames()
        for name, im in frames.items():
            im.save(hero / "frames" / f"{name}.png")
        frames["idle"].save(hero / "master.png")
        (hero / "master.m8.json").write_text(json.dumps({"schema": "mode8.asset/1", "frames": {"animations": TICKED}}))
        (hero / "boxes.json").write_text(json.dumps({"schema": "mode8.boxes/1",
                                                     "frames": {"attack": {"hitbox": None}}}))
        (root / "assets" / "coin").mkdir(parents=True)
        Image.new("RGBA", (8, 8), (240, 200, 40, 255)).save(root / "assets" / "coin" / "master.png")
        (root / "assets" / "notes").mkdir()
        gp.write_project(root / "godot", "game", main_scene="res://main.tscn")
        (root / "godot" / "main.tscn").write_text('[gd_scene format=3]\n\n[node name="Main" type="Node2D"]\n')
        (root / "godot" / "art" / "props").mkdir(parents=True)
        Image.new("RGBA", (8, 8), (0, 0, 0, 0)).save(root / "godot" / "art" / "props" / "coin.png")
        cls.first = export_project_asset(root, "hero")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_resolve_reads_frames_timing_boxes_and_out_dir_from_the_project(self):
        args = resolve_project_export(self.root, "hero")
        self.assertEqual(args["inputs"], str(self.root / "assets" / "hero" / "frames"))
        self.assertEqual(args["out_dir"], str(self.root / "godot" / "art" / "hero"))
        self.assertEqual(args["formats"], ["godot", "godot_scene"])
        self.assertEqual(args["animations"]["attack"]["durations"], [2, 1, 3])
        self.assertEqual(args["master"], str(self.root / "assets" / "hero" / "master.png"))
        self.assertEqual(args["box_overrides"], str(self.root / "assets" / "hero" / "boxes.json"))
        self.assertEqual(self.first["godot_scene"]["kind"], "character")
        self.assertNotIn("attack", self.first["godot_scene"]["hitbox_frames"])  # boxes.json removed it
        with self.assertRaises(NotFoundError) as cm:
            resolve_project_export(self.root, "dragon")
        self.assertEqual(cm.exception.extra.get("param"), "asset")
        self.assertIn("hero", str(cm.exception))

    def test_refresh_godot_reexports_and_keeps_the_game(self):
        from mode8.starters import refresh_godot

        main = (self.root / "godot" / "main.tscn").read_text()
        rep = refresh_godot(self.root)
        self.assertEqual([(r["asset"], r["kind"]) for r in rep["refreshed"]], [("hero", "character")])
        self.assertEqual(rep["props"], ["coin"])
        self.assertEqual(rep["skipped"], ["notes"])
        with Image.open(self.root / "godot" / "art" / "props" / "coin.png") as im:
            self.assertEqual(im.convert("RGBA").getpixel((3, 3)), (240, 200, 40, 255))
        self.assertEqual((self.root / "godot" / "main.tscn").read_text(), main)
        with self.assertRaises(NotFoundError):
            refresh_godot(self.root, assets=["dragon"])
        with self.assertRaises(NotFoundError):
            refresh_godot(self.tmp)
        ok, why = gp.render_support()
        if ok:
            chk = gp.load_check(self.root / "godot")
            self.assertTrue(chk["ok"], chk["errors"][:5])


class StarterArtManifestTest(unittest.TestCase):
    def test_manifest_has_a_hero_and_an_enemy_per_template(self):
        from mode8.drafts import ARCHETYPES
        from mode8.starters import TEMPLATES, starter_art_entry, starter_art_manifest, starter_art_master

        doc = starter_art_manifest()
        self.assertEqual(doc["schema"], "mode8.starter_art/1")
        for t in TEMPLATES:
            for role in ("hero", "enemy"):
                e = starter_art_entry(t, role)
                self.assertIsNotNone(e, (t, role))
                self.assertIn(e["archetype"], ARCHETYPES)
                self.assertLessEqual(e["candidates"], 4)  # D3
                self.assertIn(e["palette"], PALETTES)
                if e["status"] == "pending":
                    self.assertIsNone(starter_art_master(t, role))
        self.assertEqual(len({e["seed"] for e in doc["assets"]}), len(doc["assets"]))


# --------------------------------------------------------------------------- captures

CANVAS = (160, 120)
BG = (0x20, 0x20, 0x30)
SCALE = 2
LAYOUT = (("idle", 40, 100), ("walk_1", 120, 100))
GOLDEN_FILE = GOLDEN / "engines_knight_x2.png"


def _expected() -> Image.Image:
    frames = _knight_frames()
    px, py = pivot_from_master(frames["idle"])
    canvas = Image.new("RGBA", CANVAS, (*BG, 255))
    for name, x, y in LAYOUT:
        im = frames[name]
        big = im.resize((im.width * SCALE, im.height * SCALE), Image.NEAREST)
        canvas.alpha_composite(big, (x - SCALE * px, y - SCALE * py))
    return canvas.convert("RGB")


def _check_capture(test: unittest.TestCase, shot: Image.Image, engine: str) -> None:
    shot = shot.convert("RGB")
    expected = _expected()
    test.assertEqual(shot.size, expected.size, engine)
    diff = np.abs(np.asarray(shot, int) - np.asarray(expected, int)).sum(-1) > 0
    test.assertEqual(int(diff.sum()), 0, f"{engine}: {int(diff.sum())} px differ from the source composition")
    if os.environ.get("MODE8_UPDATE_GOLDEN"):
        GOLDEN.mkdir(parents=True, exist_ok=True)
        expected.save(GOLDEN_FILE)
    test.assertTrue(GOLDEN_FILE.is_file(), "golden missing: run with MODE8_UPDATE_GOLDEN=1")
    with Image.open(GOLDEN_FILE) as g:
        gold = np.asarray(g.convert("RGB"), int)
    test.assertEqual(int((np.abs(np.asarray(shot, int) - gold).sum(-1) > 0).sum()), 0, f"{engine} vs golden")


GODOT_SCENE = """extends Node2D
func _ready() -> void:
	var frames: SpriteFrames = load("res://knight/knight.tres")
	for spec in %(layout)s:
		var s := AnimatedSprite2D.new()
		s.sprite_frames = frames
		s.animation = &"all"
		s.frame = spec[0]
		s.centered = false
		s.offset = Vector2(-%(px)d, -%(py)d)
		s.scale = Vector2(%(scale)d, %(scale)d)
		s.position = Vector2(spec[1], spec[2])
		add_child(s)
"""


class EngineCaptureTest(unittest.TestCase):
    def test_godot_capture_matches_the_golden(self):
        ok, why = gp.render_support()
        if not ok:
            self.skipTest(why)
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        proj = tmp / "game"
        gp.write_project(proj, "engines_capture", viewport=CANVAS, clear_color=tuple(c / 255 for c in BG))
        frames = _knight_frames()
        names = [n for n, _, _ in LAYOUT]
        export_sprites(str(KNIGHT), str(proj / "knight"), name="knight", formats=["godot"],
                       animations={"all": {"frames": names, "fps": 1}})
        px, py = pivot_from_master(frames["idle"])
        layout = "[" + ", ".join(f"[{i}, {x}, {y}]" for i, (_, x, y) in enumerate(LAYOUT)) + "]"
        (proj / "shot.gd").write_text(GODOT_SCENE % {"layout": layout, "px": px, "py": py, "scale": SCALE})
        (proj / "shot.tscn").write_text('[gd_scene load_steps=2 format=3]\n\n[ext_resource type="Script" '
                                        'path="shot.gd" id="1"]\n\n[node name="Shot" type="Node2D"]\nscript = '
                                        'ExtResource("1")\n')
        r = gp.capture(proj, "res://shot.tscn", {"knight": 5}, tmp / "out")
        self.assertTrue(r["ok"], r["errors"] or r["log"][-10:])
        _check_capture(self, Image.open(r["files"]["knight"]), "godot")


PIXI_SHOT = """
(async () => {
  PIXI.TextureSource.defaultOptions.scaleMode = 'nearest';
  const app = new PIXI.Application();
  await app.init({width: %(w)d, height: %(h)d, background: '%(bg)s', antialias: false, resolution: 1,
                  preference: 'webgl', preserveDrawingBuffer: true});
  const sheet = await PIXI.Assets.load('out/knight_pixi.json');
  for (const [frame, x, y] of %(layout)s) {
    const s = new PIXI.Sprite(sheet.textures[frame]);
    s.scale.set(%(scale)d);
    s.position.set(x, y);
    app.stage.addChild(s);
  }
  app.render();
  return app.canvas.toDataURL('image/png');
})()
"""

# WebGL like Pixi: Phaser's CANVAS renderer in Chromium shifts some 2x texel columns by one pixel (measured
# 1532 px off on this layout), the WebGL renderer is exact.
PHASER_SHOT = """
new Promise((resolve) => {
  new Phaser.Game({type: Phaser.WEBGL, width: %(w)d, height: %(h)d, backgroundColor: '%(bg)s', pixelArt: true,
    render: {preserveDrawingBuffer: true},
    banner: false, audio: {noAudio: true},
    scene: {
      preload() { this.load.atlas('knight', 'out/knight_atlas.png', 'out/knight_phaser_atlas.json'); },
      create() {
        for (const [frame, x, y] of %(layout)s) this.add.sprite(x, y, 'knight', frame).setScale(%(scale)d);
        this.game.events.once('postrender', () => resolve(this.game.canvas.toDataURL('image/png')));
      }}});
})
"""


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def _web_skip() -> str | None:
    missing = [str(p) for p in BUNDLES.values() if not p.is_file()]
    if missing:
        return "engine bundles missing (run `npm ci` in tests/conformance): " + ", ".join(missing)
    try:
        from browser_harness import find_browser
    except Exception as exc:  # pragma: no cover - harness import problems
        return f"browser harness unavailable: {exc}"
    if not find_browser():
        return "no Chromium/Chrome binary"
    return None


@unittest.skipIf(_web_skip(), _web_skip() or "")
class WebEngineCaptureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from browser_harness import BrowserSession

        cls.tmp = Path(tempfile.mkdtemp())
        site = cls.tmp / "site"
        (site / "vendor").mkdir(parents=True)
        for name, path in BUNDLES.items():
            shutil.copyfile(path, site / "vendor" / name)
        export_sprites(str(KNIGHT), str(site / "out"), name="knight", formats=["pixi", "phaser"])
        (site / "index.html").write_text('<!doctype html><html><body><script src="vendor/pixi.min.js"></script>'
                                         '<script src="vendor/phaser.min.js"></script></body></html>')
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(site)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.browser = BrowserSession()
        cls.browser.goto(f"http://127.0.0.1:{cls.server.server_address[1]}/index.html")
        cls.browser.wait_for("typeof PIXI === 'object' && typeof Phaser === 'object'", timeout=20)
        cls.args = {"w": CANVAS[0], "h": CANVAS[1], "bg": "#%02x%02x%02x" % BG, "scale": SCALE,
                    "layout": json.dumps([list(t) for t in LAYOUT])}

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _shot(self, script: str) -> Image.Image:
        url = self.browser.evaluate(script % self.args, timeout=30)
        im = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))
        if os.environ.get("MODE8_CAPTURE_DIR"):
            im.save(Path(os.environ["MODE8_CAPTURE_DIR"]) / f"{self._testMethodName}.png")
        return im

    def test_pixi_capture_matches_the_golden(self):
        _check_capture(self, self._shot(PIXI_SHOT), "pixi")

    def test_phaser_capture_matches_the_golden(self):
        _check_capture(self, self._shot(PHASER_SHOT), "phaser")


if __name__ == "__main__":
    unittest.main()
