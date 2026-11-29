"""Tests for mode8.maps: height fields, pixel-quantized normal maps, emission masks and Godot export."""
from __future__ import annotations

from mode8.errors import NotFoundError
import math
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from mode8 import maps
from mode8.export import pack_atlas
from mode8.pixelize import load_palette, resolve_palette, srgb_to_oklab

GODOT = shutil.which("godot") or ("/usr/bin/godot" if os.path.exists("/usr/bin/godot") else None)
BLACK = (0, 0, 0, 255)


def _blob(w: int = 12, h: int = 10, fill=(120, 80, 200, 255), outline: bool = True) -> Image.Image:
    a = np.zeros((h, w, 4), dtype=np.uint8)
    a[1 : h - 1, 1 : w - 1] = BLACK if outline else fill
    a[2 : h - 2, 2 : w - 2] = fill
    return Image.fromarray(a, "RGBA")


def _decode(nmap: Image.Image) -> tuple[np.ndarray, np.ndarray]:
    arr = np.asarray(nmap).astype(np.float64)
    return arr[..., :3] / 255.0 * 2.0 - 1.0, arr[..., 3]


def _palette_sprite(pal_name: str, size: int = 16) -> tuple[Image.Image, np.ndarray]:
    """A black-outlined sprite made of horizontal stripes, one per palette color."""
    pal = load_palette(resolve_palette(pal_name)).astype(np.uint8)
    a = np.zeros((len(pal) + 2, size, 4), dtype=np.uint8)
    a[:, :] = BLACK
    for i, c in enumerate(pal):
        a[1 + i, 1 : size - 1, :3] = c
    return Image.fromarray(a, "RGBA"), pal


class HeightFieldTests(unittest.TestCase):
    def test_range_dtype_and_transparent_zero(self) -> None:
        im = _blob()
        h = maps.height_field(im)
        self.assertEqual(h.dtype, np.float32)
        self.assertEqual(h.shape, (10, 12))
        self.assertGreaterEqual(float(h.min()), 0.0)
        self.assertLessEqual(float(h.max()), 1.0)
        alpha = np.asarray(im)[..., 3]
        self.assertTrue(np.all(h[alpha < 128] == 0.0))
        self.assertTrue(np.all(h[alpha >= 128] > 0.0))

    def test_hemisphere_profile_without_luma(self) -> None:
        h = maps.height_field(_blob(), bevel=2.5, luma_weight=0.0)
        edge = math.sqrt(1 - (1 - 1 / 2.5) ** 2)
        ring2 = math.sqrt(1 - (1 - 2 / 2.5) ** 2)
        self.assertAlmostEqual(float(h[1, 5]), edge, places=5)
        self.assertAlmostEqual(float(h[2, 5]), ring2, places=5)
        self.assertAlmostEqual(float(h[5, 5]), 1.0, places=5)
        # Monotone from the rim inward along a row.
        row = h[5, 1:6]
        self.assertTrue(np.all(np.diff(row) >= -1e-6))

    def test_exact_euclidean_diagonal_distance(self) -> None:
        a = np.zeros((9, 9, 4), dtype=np.uint8)
        a[:, :] = (200, 200, 200, 255)
        a[0, 0, 3] = 0  # a single transparent corner hole
        im = Image.fromarray(a, "RGBA")
        h = maps.height_field(im, bevel=8.0, luma_weight=0.0)
        # Pixel (3, 3): nearest seed is the border row/col at distance 3 -> d = 4.
        self.assertAlmostEqual(float(h[3, 3]), math.sqrt(1 - (1 - 4 / 8) ** 2), places=5)

    def test_large_bevel_uses_chamfer_and_stays_bounded(self) -> None:
        im = _blob(60, 50, outline=False)
        h = maps.height_field(im, bevel=40.0, luma_weight=0.0)
        self.assertTrue(np.all((h >= 0) & (h <= 1)))
        self.assertGreater(float(h[25, 30]), float(h[2, 30]))

    def test_parts_boundaries_seed_separate_bevels(self) -> None:
        im = _blob(14, 10, outline=False)
        plain = maps.height_field(im, luma_weight=0.0)
        parts = np.zeros((10, 14), dtype=np.uint8)
        parts[:, :7] = 1
        parts[:, 7:] = 2
        split = maps.height_field(im, parts_arr=parts, luma_weight=0.0)
        edge = math.sqrt(1 - (1 - 1 / 2.5) ** 2)
        # Pixels either side of the part seam become rim pixels.
        self.assertAlmostEqual(float(split[5, 6]), edge, places=5)
        self.assertAlmostEqual(float(split[5, 7]), edge, places=5)
        self.assertGreater(float(plain[5, 6]), float(split[5, 6]))

    def test_parts_shape_mismatch_raises(self) -> None:
        with self.assertRaises(ValueError):
            maps.height_field(_blob(), parts_arr=np.zeros((3, 3), dtype=np.uint8))

    def test_one_by_one_and_empty(self) -> None:
        one = Image.new("RGBA", (1, 1), (255, 0, 0, 255))
        h = maps.height_field(one)
        self.assertEqual(h.shape, (1, 1))
        self.assertTrue(0.0 < float(h[0, 0]) <= 1.0)
        empty = Image.new("RGBA", (5, 4), (0, 0, 0, 0))
        self.assertTrue(np.all(maps.height_field(empty) == 0.0))

    def test_black_outline_does_not_crater(self) -> None:
        a = np.zeros((12, 12, 4), dtype=np.uint8)
        a[1:11, 1:11] = (220, 220, 220, 255)
        a[6, 3:9] = BLACK  # interior black line
        im = Image.fromarray(a, "RGBA")
        h = maps.height_field(im, luma_weight=1.0)
        self.assertGreater(float(h[6, 5]), 0.5)

    def test_luma_modulates_plateau(self) -> None:
        a = np.zeros((12, 12, 4), dtype=np.uint8)
        a[1:11, 1:11] = (40, 40, 40, 255)
        a[1:11, 6:11] = (240, 240, 240, 255)
        h = maps.height_field(Image.fromarray(a, "RGBA"), luma_weight=0.5)
        self.assertGreater(float(h[5, 8]), float(h[5, 4]))

    def test_invalid_params(self) -> None:
        for kw in ({"bevel": 0}, {"bevel": -1}, {"bevel": float("nan")}, {"luma_weight": 1.5}, {"luma_weight": -0.1}):
            with self.assertRaises(ValueError, msg=kw):
                maps.height_field(_blob(), **kw)


class NormalMapTests(unittest.TestCase):
    def test_unit_length_alpha_and_neutral_transparent(self) -> None:
        im = _blob()
        for levels in (0, 8, 16):
            nmap = maps.normal_map_image(im, levels=levels)
            self.assertEqual(nmap.mode, "RGBA")
            arr = np.asarray(nmap)
            n, alpha = _decode(nmap)
            opaque = np.asarray(im)[..., 3] >= 128
            length = np.linalg.norm(n[opaque], axis=-1)
            self.assertTrue(np.all(np.abs(length - 1.0) < 0.02), levels)
            self.assertTrue(np.all(alpha[opaque] == 255))
            self.assertTrue(np.all(arr[~opaque] == np.array(maps.NEUTRAL_NORMAL, dtype=np.uint8)))

    def test_convention_right_is_red_up_is_green(self) -> None:
        arr = np.asarray(maps.normal_map_image(_blob(), levels=0))
        self.assertGreater(int(arr[5, 10, 0]), 128)  # right rim faces +X
        self.assertLess(int(arr[5, 1, 0]), 128)  # left rim faces -X
        self.assertGreater(int(arr[1, 5, 1]), 128)  # top rim faces +Y (up)
        self.assertLess(int(arr[8, 5, 1]), 128)  # bottom rim faces -Y
        self.assertEqual(tuple(arr[5, 5, :3]), (128, 128, 255))  # flat plateau

    def test_quantized_directions_and_tilt_bands(self) -> None:
        im = Image.new("RGBA", (24, 24), (0, 0, 0, 0))
        disc = np.zeros((24, 24, 4), dtype=np.uint8)
        yy, xx = np.mgrid[:24, :24]
        inside = (yy - 11.5) ** 2 + (xx - 11.5) ** 2 <= 11 ** 2
        disc[inside] = (150, 150, 170, 255)
        im = Image.fromarray(disc, "RGBA")
        for levels in (4, 8, 16):
            n, _ = _decode(maps.normal_map_image(im, levels=levels, bevel=4.0))
            sel = inside & (np.hypot(n[..., 0], n[..., 1]) > 0.05)
            self.assertTrue(sel.any())
            az = np.arctan2(n[sel, 1], n[sel, 0])
            step = 2 * math.pi / levels
            resid = np.abs((az / step) - np.round(az / step)) * step
            self.assertTrue(np.all(resid < 0.03), levels)
            self.assertLessEqual(len(np.unique(np.round(az / step).astype(int) % levels)), levels)
            tilt = np.degrees(np.arccos(np.clip(n[inside, 2], -1, 1)))
            for t in tilt:
                self.assertTrue(min(abs(t - b) for b in (0.0, 30.0, 55.0)) < 1.5, t)
        cont = maps.normal_map_image(im, levels=0, bevel=4.0)
        quant = maps.normal_map_image(im, levels=8, bevel=4.0)
        n_cont = len({tuple(c) for c in np.asarray(cont)[inside][:, :3]})
        n_quant = len({tuple(c) for c in np.asarray(quant)[inside][:, :3]})
        self.assertLess(n_quant, n_cont)
        self.assertLessEqual(n_quant, 1 + 2 * 8)

    def test_zero_strength_is_flat(self) -> None:
        arr = np.asarray(maps.normal_map_image(_blob(), strength=0.0))
        opaque = arr[..., 3] == 255
        self.assertTrue(np.all(arr[opaque][:, :3] == np.array([128, 128, 255])))

    def test_parts_seams_bevel(self) -> None:
        im = _blob(14, 10, outline=False)
        parts = np.zeros((10, 14), dtype=np.uint8)
        parts[:, :7] = 1
        parts[:, 7:] = 2
        plain = np.asarray(maps.normal_map_image(im, levels=0))
        split = np.asarray(maps.normal_map_image(im, parts_arr=parts, levels=0))
        self.assertEqual(int(plain[5, 6, 0]), 128)
        self.assertGreater(int(split[5, 6, 0]), 128)  # left part's right rim faces right
        self.assertLess(int(split[5, 7, 0]), 128)  # right part's left rim faces left

    def test_edge_cases(self) -> None:
        one = maps.normal_map_image(Image.new("RGBA", (1, 1), (255, 0, 0, 255)))
        self.assertEqual(one.getpixel((0, 0)), (128, 128, 255, 255))
        empty = maps.normal_map_image(Image.new("RGBA", (3, 2), (0, 0, 0, 0)))
        self.assertTrue(np.all(np.asarray(empty) == np.array(maps.NEUTRAL_NORMAL, dtype=np.uint8)))
        rgb = maps.normal_map_image(Image.new("RGB", (4, 4), (10, 200, 30)))
        self.assertEqual(rgb.size, (4, 4))
        self.assertTrue(np.all(np.asarray(rgb)[..., 3] == 255))
        thin = np.zeros((7, 7, 4), dtype=np.uint8)
        thin[3, :] = (200, 100, 50, 255)  # 1px line
        n, _ = _decode(maps.normal_map_image(Image.fromarray(thin, "RGBA")))
        self.assertTrue(np.all(np.isfinite(n)))

    def test_invalid_params(self) -> None:
        for kw in ({"bevel": 0}, {"strength": -1}, {"levels": -1}, {"levels": 2.5}, {"levels": True}):
            with self.assertRaises(ValueError, msg=kw):
                maps.normal_map_image(_blob(), **kw)


class EmissionTests(unittest.TestCase):
    def _auto_expect(self, pal: np.ndarray, min_c: float = 0.13, min_l: float = 0.58) -> list[bool]:
        lab = srgb_to_oklab(pal.astype(float))
        out = []
        for L, a, b in lab:
            c, h = np.hypot(a, b), math.degrees(math.atan2(b, a)) % 360.0
            ok = c >= min_c and L >= min_l
            if 115.0 <= h <= 170.0:  # foliage-green hues must be acid-neon bright to glow
                ok = ok and c >= 0.20 and L >= 0.85
            out.append(bool(ok))
        return out

    def test_auto_cyberpunk_neon(self) -> None:
        im, pal = _palette_sprite("cyberpunk_neon")
        mask = np.asarray(maps.emission_mask_image(im))
        expect = self._auto_expect(pal)
        lit = {tuple(int(v) for v in c) for c, e in zip(pal, expect) if e}
        for i, (c, e) in enumerate(zip(pal, expect)):
            self.assertEqual(bool(mask[1 + i, 5, 3]), e, tuple(c))
        # Hot neon magenta / lime / orange glow; deep indigo shadows and chrome greys stay dark.
        for glow in ((240, 52, 152), (196, 252, 64), (252, 100, 32), (48, 236, 240)):
            self.assertIn(glow, lit)
        for dark in ((24, 20, 52), (44, 32, 84), (64, 68, 88), (216, 224, 232)):
            self.assertNotIn(dark, lit)
        self.assertTrue(np.all(mask[0, :, 3] == 0))  # outline row
        self.assertTrue(np.all(mask[:, 0, 3] == 0))

    def test_default_min_chroma_catches_bright_neon_cyan(self) -> None:
        # #30ecf0 sits at OKLab chroma ~0.139: just under the old 0.14 default, above the new 0.13.
        cyan = np.array([[48, 236, 240]], dtype=float)
        L, a, b = srgb_to_oklab(cyan)[0]
        self.assertGreater(np.hypot(a, b), 0.13)
        self.assertLess(np.hypot(a, b), 0.14)
        self.assertGreaterEqual(L, 0.58)
        im = _blob(fill=(48, 236, 240, 255))
        mask = np.asarray(maps.emission_mask_image(im))
        self.assertTrue(np.all(mask[2:8, 2:10, 3] == 255))
        self.assertFalse(np.asarray(maps.emission_mask_image(im, min_chroma=0.14))[..., 3].any())
        rep = None
        with tempfile.TemporaryDirectory() as td:
            im.save(Path(td) / "cyan.png")
            rep = maps.generate_lighting_maps(str(Path(td) / "cyan.png"), str(Path(td) / "o"))
        self.assertEqual(rep["emissive_pixels"], 6 * 8)

    def test_auto_nes_flame_prop(self) -> None:
        im, pal = _palette_sprite("nes_flame_prop")
        mask = np.asarray(maps.emission_mask_image(im))
        rows = {tuple(int(v) for v in c): bool(mask[1 + i, 5, 3]) for i, c in enumerate(pal)}
        self.assertTrue(rows[(228, 76, 28)])  # torch orange
        self.assertTrue(rows[(248, 184, 32)])  # gold glow
        self.assertTrue(rows[(60, 188, 252)])  # arcane cyan
        self.assertFalse(rows[(52, 44, 68)])  # iron bracket
        self.assertFalse(rows[(108, 104, 132)])  # forged steel
        self.assertFalse(rows[(188, 196, 220)])  # silver blade
        # Emissive pixels keep their color at full alpha; the rest is fully clear.
        arr = np.asarray(im)
        on = mask[..., 3] == 255
        self.assertTrue(np.array_equal(mask[on][:, :3], arr[on][:, :3]))
        self.assertTrue(np.all(mask[~on] == 0))

    def test_explicit_hex_and_list_specs(self) -> None:
        im, _ = _palette_sprite("cyberpunk_neon")
        a = np.asarray(maps.emission_mask_image(im, emissive="#30ecf0, #F03498"))
        on = {tuple(int(v) for v in c) for c in a[a[..., 3] == 255][:, :3]}
        self.assertEqual(on, {(48, 236, 240), (240, 52, 152)})
        b = np.asarray(maps.emission_mask_image(im, emissive=["30ecf0", (240, 52, 152)]))
        self.assertTrue(np.array_equal(a, b))
        c = np.asarray(maps.emission_mask_image(im, emissive=(240, 52, 152)))
        self.assertEqual(int((c[..., 3] == 255).sum()), 14)

    def test_black_never_emissive(self) -> None:
        im, _ = _palette_sprite("cyberpunk_neon")
        arr = np.asarray(im)
        black = np.all(arr[..., :3] == 0, axis=-1)
        for spec in ("auto",):
            m = np.asarray(maps.emission_mask_image(im, emissive=spec, min_chroma=0.0, min_lightness=0.0))
            self.assertTrue(np.all(m[black, 3] == 0))

    def test_transparent_never_emissive(self) -> None:
        a = np.zeros((2, 2, 4), dtype=np.uint8)
        a[..., :3] = (240, 52, 152)
        a[0, 0, 3] = 255
        m = np.asarray(maps.emission_mask_image(Image.fromarray(a, "RGBA"), emissive="#f03498"))
        self.assertEqual(int((m[..., 3] > 0).sum()), 1)

    def test_invalid_specs(self) -> None:
        im = _blob()
        for bad in ("#12345", "#gggggg", "", " , ", [], ["#ff0000", "nope"], [(1, 2)], [(1, 2, 300)],
                    [(1.0, 2, 3)], 42, None, b"#ff0000"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                maps.emission_mask_image(im, emissive=bad)
        with self.assertRaises(ValueError):
            maps.emission_mask_image(im, min_chroma=-0.1)
        with self.assertRaises(ValueError):
            maps.emission_mask_image(im, min_lightness=2.0)


class GodotTextTests(unittest.TestCase):
    def test_canvas_texture(self) -> None:
        text = maps.build_godot_canvas_texture("res://a/hero_atlas.png", "res://a/hero_atlas_n.png")
        self.assertTrue(text.startswith('[gd_resource type="CanvasTexture" load_steps=3 format=3]'))
        self.assertIn('path="res://a/hero_atlas.png"', text)
        self.assertIn('normal_texture = ExtResource("2_normal")', text)
        self.assertIn('diffuse_texture = ExtResource("1_diffuse")', text)
        self.assertIn("texture_filter = 1", text)
        for bad in ("/abs/hero.png", "res://x\ny.png", "res://x\x00.png", 'res://x".png', None):
            with self.assertRaises(ValueError):
                maps.build_godot_canvas_texture(bad, "res://n.png")
            with self.assertRaises(ValueError):
                maps.build_godot_canvas_texture("res://d.png", bad)
        # BC13: paths relative to the .tres (the default export form) are valid references.
        rel = maps.build_godot_canvas_texture("hero_atlas.png", "../maps/hero_atlas_n.png")
        self.assertIn('path="hero_atlas.png"', rel)
        self.assertIn('path="../maps/hero_atlas_n.png"', rel)

    def test_emission_shader_and_material(self) -> None:
        sh = maps.build_godot_emission_shader()
        self.assertIn("shader_type canvas_item;", sh)
        self.assertIn("render_mode unshaded, blend_add;", sh)
        self.assertIn("uniform sampler2D emission_tex : filter_nearest;", sh)
        self.assertIn("uniform float glow_strength : hint_range(0.0, 4.0) = 1.2;", sh)
        self.assertIn("texture(emission_tex, UV)", sh)
        # The glow keeps the node's vertex modulate but is never dimmed by the diffuse texel (which is
        # what fragment()'s incoming COLOR holds), so COLOR is captured in vertex() instead.
        self.assertIn("varying vec4 v_modulate;", sh)
        self.assertIn("void vertex() {\n\tv_modulate = COLOR;\n}", sh)
        self.assertIn("COLOR = vec4(em.rgb * glow_strength * v_modulate.rgb, em.a * v_modulate.a);", sh)
        frag = sh.split("void fragment()", 1)[1]
        self.assertNotIn("* COLOR", frag)
        mat = maps.build_godot_emission_material("res://s.gdshader", "res://e.png", glow_strength=2)
        self.assertTrue(mat.startswith('[gd_resource type="ShaderMaterial" load_steps=3 format=3]'))
        self.assertIn('shader_parameter/emission_tex = ExtResource("2_emission")', mat)
        self.assertIn("shader_parameter/glow_strength = 2.0", mat)
        for kw in ({"shader_res_path": "/abs/s.gdshader"}, {"emission_res_path": "res://e\r.png"},
                   {"glow_strength": 9}):
            args = {"shader_res_path": "res://s.gdshader", "emission_res_path": "res://e.png", **kw}
            with self.assertRaises(ValueError):
                maps.build_godot_emission_material(**args)
        rel = maps.build_godot_emission_material("s.gdshader", "e.png")  # BC13: relative to the .tres
        self.assertIn('path="s.gdshader"', rel)
        self.assertIn('path="e.png"', rel)


class GenerateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.src = self.tmp / "src"
        self.src.mkdir()
        im, _ = _palette_sprite("nes_flame_prop")
        im.save(self.src / "torch.png")
        _blob().save(self.src / "crate.png")

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_directory_batch(self) -> None:
        out = self.tmp / "out"
        rep = maps.generate_lighting_maps(str(self.src), str(out))
        self.assertEqual(rep["count"], 2)
        self.assertEqual(len(rep["files"]), 4)
        for key in ("out_dir", "normal_files", "emission_files", "emissive_pixels", "bevel", "levels"):
            self.assertIn(key, rep)
        self.assertEqual(sorted(os.path.basename(p) for p in rep["normal_files"]), ["crate_n.png", "torch_n.png"])
        self.assertEqual(sorted(os.path.basename(p) for p in rep["emission_files"]), ["crate_e.png", "torch_e.png"])
        for p in rep["files"]:
            self.assertTrue(os.path.isfile(p))
        self.assertGreater(rep["emissive_pixels"], 0)
        with Image.open(out / "torch_n.png") as n, Image.open(self.src / "torch.png") as s:
            self.assertEqual(n.size, s.size)
            self.assertEqual(n.mode, "RGBA")

    def test_single_file_named_and_list(self) -> None:
        rep = maps.generate_lighting_maps(str(self.src / "torch.png"), str(self.tmp / "o"), name="v2", levels=0)
        # one sprite: `name` is the exact base name; several: `<name>_<stem>`
        self.assertEqual([os.path.basename(p) for p in rep["files"]], ["v2_n.png", "v2_e.png"])
        many = maps.generate_lighting_maps(str(self.src), str(self.tmp / "o3"), name="v2", levels=0)
        self.assertEqual(sorted(os.path.basename(p) for p in many["files"]),
                         ["v2_crate_e.png", "v2_crate_n.png", "v2_torch_e.png", "v2_torch_n.png"])
        rep2 = maps.generate_lighting_maps([str(self.src / "torch.png"), str(self.src / "torch.png")],
                                           str(self.tmp / "o2"), emissive="#e44c1c")
        self.assertEqual(rep2["count"], 1)
        self.assertEqual(rep2["emissive_pixels"], 14)

    def test_invalid_names(self) -> None:
        for bad in ("..", "a/b", "../x", "", "-x", "a..b", ".a", "a b", "a\\b", "x" * 129, 5):
            with self.assertRaises(ValueError, msg=bad):
                maps.generate_lighting_maps(str(self.src), str(self.tmp / "o"), name=bad)
        self.assertFalse((self.tmp / "o").exists())

    def test_dotted_names_are_allowed(self) -> None:
        rep = maps.generate_lighting_maps(str(self.src / "crate.png"), str(self.tmp / "o"), name="v1.2")
        self.assertEqual([os.path.basename(p) for p in rep["files"]], ["v1.2_n.png", "v1.2_e.png"])
        self.assertEqual(maps._validate_name("x" * 128), "x" * 128)

    def test_rerun_into_source_dir_skips_generated_maps(self) -> None:
        first = maps.generate_lighting_maps(str(self.src), str(self.src))
        self.assertEqual(first["count"], 2)
        self.assertTrue((self.src / "crate_n.png").is_file())
        # Re-running into the same folder must not treat crate_n.png / torch_e.png ... as sprites.
        again = maps.generate_lighting_maps(str(self.src), str(self.src))
        self.assertEqual(again["count"], 2)
        self.assertEqual(sorted(os.path.basename(m["input"]) for m in again["maps"]), ["crate.png", "torch.png"])
        self.assertEqual(sorted(p.name for p in self.src.iterdir()),
                         ["crate.png", "crate_e.png", "crate_n.png", "torch.png", "torch_e.png", "torch_n.png"])
        named = maps.generate_lighting_maps(str(self.src), str(self.src), name="v2")
        self.assertEqual(named["count"], 2)
        # Scanning a *different* directory keeps every PNG, including ones that look like maps.
        out = self.tmp / "elsewhere"
        rep = maps.generate_lighting_maps(str(self.src), str(out))
        self.assertEqual(rep["count"], 10)  # 2 sprites + 4 plain maps + 4 v2 maps

    def test_refuses_to_clobber_inputs(self) -> None:
        # Writing next to explicitly listed sources: crate.png -> crate_n.png would overwrite the input crate_n.png.
        _blob().save(self.src / "crate_n.png")
        before = (self.src / "crate_n.png").read_bytes()
        with self.assertRaises(ValueError):
            maps.generate_lighting_maps([str(self.src / "crate.png"), str(self.src / "crate_n.png"),
                                         str(self.src / "torch.png")], str(self.src))
        self.assertEqual((self.src / "crate_n.png").read_bytes(), before)
        self.assertFalse((self.src / "torch_n.png").exists())

    def test_refuses_duplicate_output_stems(self) -> None:
        other = self.tmp / "other"
        other.mkdir()
        _blob().save(other / "crate.png")
        out = self.tmp / "out"
        with self.assertRaises(ValueError):
            maps.generate_lighting_maps([str(self.src), str(other)], str(out))
        self.assertFalse(out.exists())

    def test_parts_path_and_errors(self) -> None:
        parts = np.zeros((10, 12), dtype=np.uint8)
        parts[:, 6:] = 3
        Image.fromarray(parts, "L").save(self.tmp / "parts.png")
        rep = maps.generate_lighting_maps(str(self.src / "crate.png"), str(self.tmp / "o"), parts=str(self.tmp / "parts.png"))
        self.assertEqual(rep["count"], 1)
        with self.assertRaises(ValueError):  # torch is a different size from the parts map
            maps.generate_lighting_maps(str(self.src / "torch.png"), str(self.tmp / "o3"), parts=str(self.tmp / "parts.png"))
        with self.assertRaises(NotFoundError):
            maps.generate_lighting_maps(str(self.tmp / "missing.png"), str(self.tmp / "o"))
        with self.assertRaises(NotFoundError):
            maps.generate_lighting_maps(str(self.tmp / "o"), str(self.tmp / "o4"), parts=str(self.tmp / "nope.png"))
        for kw in ({"bevel": 0}, {"strength": -1}, {"levels": -2}, {"emissive": "#xyz"}):
            with self.assertRaises(ValueError, msg=kw):
                maps.generate_lighting_maps(str(self.src), str(self.tmp / "o5"), **kw)


class AtlasExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        torch, _ = _palette_sprite("nes_flame_prop", size=10)
        self.frames = {
            "idle_0": _blob(12, 10, fill=(240, 52, 152, 255)),
            "idle_1": _blob(9, 14, fill=(64, 68, 88, 255)),
            "walk_0": torch,
        }

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_exact_rect_alignment(self) -> None:
        atlas, meta = pack_atlas(self.frames, padding=2, image_name="hero_atlas.png")
        rep = maps.export_lighting_maps_for_atlas(self.frames, meta, str(self.tmp), name="hero")
        names = sorted(os.path.basename(p) for p in rep["files"])
        self.assertEqual(names, ["hero_atlas_e.png", "hero_atlas_n.png", "hero_emission.gdshader",
                                 "hero_emission.tres", "hero_lit.tres"])
        with Image.open(self.tmp / "hero_atlas_n.png") as n_im, Image.open(self.tmp / "hero_atlas_e.png") as e_im:
            n_atlas, e_atlas = np.asarray(n_im.convert("RGBA")), np.asarray(e_im.convert("RGBA"))
        self.assertEqual(n_atlas.shape[:2], (atlas.height, atlas.width))
        self.assertEqual(e_atlas.shape[:2], (atlas.height, atlas.width))
        covered = np.zeros((atlas.height, atlas.width), dtype=bool)
        for fname, im in self.frames.items():
            r = meta["frames"][fname]["frame"]
            sl = (slice(r["y"], r["y"] + r["h"]), slice(r["x"], r["x"] + r["w"]))
            self.assertTrue(np.array_equal(n_atlas[sl], np.asarray(maps.normal_map_image(im))))
            self.assertTrue(np.array_equal(e_atlas[sl], np.asarray(maps.emission_mask_image(im))))
            covered[sl] = True
        # Diffuse and normal alpha coincide pixel-for-pixel; padding stays neutral / clear.
        diffuse_opaque = np.asarray(atlas)[..., 3] >= 128
        self.assertTrue(np.array_equal(diffuse_opaque, n_atlas[..., 3] == 255))
        self.assertTrue(np.all(n_atlas[~covered] == np.array(maps.NEUTRAL_NORMAL, dtype=np.uint8)))
        self.assertTrue(np.all(e_atlas[~covered] == 0))
        self.assertTrue(np.all(e_atlas[e_atlas[..., 3] > 0][:, :3] == np.asarray(atlas)[e_atlas[..., 3] > 0][:, :3]))
        self.assertEqual(rep["emissive_pixels"], int((e_atlas[..., 3] > 0).sum()))
        self.assertGreater(rep["emissive_pixels"], 0)
        # BC13: every reference is relative to the .tres that holds it (no res:// prefix by default).
        lit = (self.tmp / "hero_lit.tres").read_text()
        self.assertIn('path="hero_atlas.png"', lit)
        self.assertIn('path="hero_atlas_n.png"', lit)
        mat = (self.tmp / "hero_emission.tres").read_text()
        self.assertIn('path="hero_emission.gdshader"', mat)
        self.assertIn('path="hero_atlas_e.png"', mat)
        self.assertNotIn("res://", lit + mat)

    def test_toggles_prefix_and_validation(self) -> None:
        _, meta = pack_atlas(self.frames)
        rep = maps.export_lighting_maps_for_atlas(self.frames, meta, str(self.tmp / "n"), name="h",
                                                  godot_res_prefix="res://", emit_emission=False)
        self.assertEqual(sorted(os.path.basename(p) for p in rep["files"]), ["h_atlas_n.png", "h_lit.tres"])
        self.assertIn('path="res://h_atlas.png"', (self.tmp / "n" / "h_lit.tres").read_text())
        rep = maps.export_lighting_maps_for_atlas(self.frames, meta, str(self.tmp / "e"), name="h",
                                                  godot_res_prefix="res://art/", emit_normal=False, emissive="#f034a0,#e44c1c")
        self.assertEqual(len(rep["files"]), 3)
        self.assertIn('path="res://art/h_atlas_e.png"', (self.tmp / "e" / "h_emission.tres").read_text())
        for kw in ({"name": "../x"}, {"name": "a..b"}, {"godot_res_prefix": "assets"},
                   {"godot_res_prefix": "res://a\nb"}, {"emit_normal": False, "emit_emission": False}):
            with self.assertRaises(ValueError, msg=kw):
                maps.export_lighting_maps_for_atlas(self.frames, meta, str(self.tmp / "bad"), **kw)
        bad_meta = {"frames": dict(meta["frames"]), "meta": {"size": {"w": 4, "h": 4}}}
        with self.assertRaises(ValueError):
            maps.export_lighting_maps_for_atlas(self.frames, bad_meta, str(self.tmp / "bad"))
        with self.assertRaises(ValueError):
            maps.export_lighting_maps_for_atlas({"idle_0": self.frames["idle_0"]}, meta, str(self.tmp / "bad"))
        self.assertFalse((self.tmp / "bad").exists())

    def test_atlas_sized_parts_map_is_cropped(self) -> None:
        atlas, meta = pack_atlas(self.frames)
        parts = np.zeros((atlas.height, atlas.width), dtype=np.uint8)
        parts[:, : atlas.width // 2] = 1
        parts[:, atlas.width // 2 :] = 2
        Image.fromarray(parts, "L").save(self.tmp / "parts.png")
        rep = maps.export_lighting_maps_for_atlas(self.frames, meta, str(self.tmp / "p"), name="hero",
                                                  parts_path=str(self.tmp / "parts.png"), emit_emission=False)
        with Image.open(rep["normal_atlas"]) as n_im:
            n_atlas = np.asarray(n_im)
        for fname, im in self.frames.items():
            r = meta["frames"][fname]["frame"]
            sl = (slice(r["y"], r["y"] + r["h"]), slice(r["x"], r["x"] + r["w"]))
            expect = maps.normal_map_image(im, parts_arr=parts[sl])
            self.assertTrue(np.array_equal(n_atlas[sl], np.asarray(expect)))


@unittest.skipUnless(GODOT, "Godot 4 binary not available")
class GodotHeadlessTests(unittest.TestCase):
    def test_resources_load_in_godot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            assets = proj / "assets"
            assets.mkdir()
            frames = {"idle_0": _blob(12, 10, fill=(240, 52, 152, 255)), "idle_1": _blob(12, 10, fill=(64, 68, 88, 255))}
            atlas, meta = pack_atlas(frames, image_name="hero_atlas.png")
            atlas.save(assets / "hero_atlas.png")
            maps.export_lighting_maps_for_atlas(frames, meta, str(assets), name="hero")
            atlas.save(assets / "hero.v2_atlas.png")
            maps.export_lighting_maps_for_atlas(frames, meta, str(assets), name="hero.v2")
            (proj / "project.godot").write_text('config_version=5\n\n[application]\nconfig/name="maps_check"\n')
            (proj / "check.gd").write_text(
                "extends SceneTree\n"
                "func _init():\n"
                "\tvar ok := true\n"
                "\tvar ct = load(\"res://assets/hero_lit.tres\")\n"
                "\tok = ok and ct is CanvasTexture and ct.diffuse_texture is Texture2D and ct.normal_texture is Texture2D\n"
                "\tok = ok and ct.texture_filter == CanvasItem.TEXTURE_FILTER_NEAREST\n"
                "\tok = ok and ct.normal_texture.get_width() == ct.diffuse_texture.get_width()\n"
                "\tvar sh = load(\"res://assets/hero_emission.gdshader\")\n"
                "\tok = ok and sh is Shader\n"
                "\tvar names := []\n"
                "\tfor u in sh.get_shader_uniform_list():\n"
                "\t\tnames.append(u[\"name\"])\n"
                "\tok = ok and names.has(\"emission_tex\") and names.has(\"glow_strength\")\n"
                "\tvar mat = load(\"res://assets/hero_emission.tres\")\n"
                "\tok = ok and mat is ShaderMaterial and mat.shader != null\n"
                "\tok = ok and mat.get_shader_parameter(\"emission_tex\") is Texture2D\n"
                "\tok = ok and is_equal_approx(mat.get_shader_parameter(\"glow_strength\"), 1.2)\n"
                "\tvar ct2 = load(\"res://assets/hero.v2_lit.tres\")\n"
                "\tok = ok and ct2 is CanvasTexture and ct2.normal_texture is Texture2D\n"
                "\tvar mat2 = load(\"res://assets/hero.v2_emission.tres\")\n"
                "\tok = ok and mat2 is ShaderMaterial and mat2.get_shader_parameter(\"emission_tex\") is Texture2D\n"
                "\tvar spr := Sprite2D.new()\n"
                "\tspr.texture = ct\n"
                "\tspr.material = mat\n"
                "\tspr.modulate = Color(1, 0.5, 0.25, 0.5)\n"
                "\troot.add_child(spr)\n"
                "\tprint(\"MAPS_RESULT_OK\" if ok else \"MAPS_RESULT_FAIL\")\n"
                "\tquit(0 if ok else 1)\n"
            )
            env = dict(os.environ, HOME=td, XDG_CONFIG_HOME=td, XDG_DATA_HOME=td, XDG_CACHE_HOME=td)
            subprocess.run([GODOT, "--headless", "--path", str(proj), "--import"], env=env,
                           capture_output=True, text=True, timeout=180)
            res = subprocess.run([GODOT, "--headless", "--path", str(proj), "--script", "res://check.gd"], env=env,
                                 capture_output=True, text=True, timeout=120)
            log = res.stdout + res.stderr
            self.assertEqual(res.returncode, 0, log)
            self.assertIn("MAPS_RESULT_OK", log)
            self.assertNotIn("SHADER ERROR", log)
            self.assertNotIn("Parse Error", log)
            self.assertNotIn("Shader compilation failed", log)
            self.assertNotIn("ERROR:", log)


if __name__ == "__main__":
    unittest.main()
