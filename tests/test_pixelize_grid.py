"""Grid-aware pixelization (round 1 quality push, T1-1 / T1-2 / T1-3 / T1-6 / T1-7 / T1-11).

Synthetic cases pin the behavior of each step; the calibration raws in tests/quality/fixtures/raws pin the
detector and the keyer on real renders from the bundled models.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from mode8 import gen
from mode8.pixelize import (
    clean_orphan_labels,
    detect_frame,
    detect_grid,
    estimate_block,
    grid_lines,
    ground_shadow_mask,
    key_mask,
    label_components,
    map_clusters_to_palette,
    oklab_to_srgb,
    pixelize_render,
    reduce_labels,
    resample_grid,
    srgb_to_oklab,
)
from mode8.quality import checker_ratio, fidelity

FIX = Path(__file__).resolve().parent / "quality" / "fixtures"
if not FIX.is_dir():  # tests/quality is pruned from the sdist
    raise unittest.SkipTest("tests/quality/fixtures is not available (sdist)")
MANIFEST = json.loads((FIX / "manifest.json").read_text())


def _raw(name: str) -> Image.Image:
    with Image.open(FIX / "raws" / f"{name}.webp") as im:
        return im.convert("RGB")


def _upscale(arr: np.ndarray, k: int) -> np.ndarray:
    return np.repeat(np.repeat(arr, k, axis=0), k, axis=1)


def _art(h: int = 30, w: int = 30, seed: int = 0, levels: int = 6) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = rng.integers(0, levels, (h, w)) * (255 // levels)
    return np.stack([base, 255 - base, (base * 3) % 256], axis=-1).astype(np.uint8)


class TestGridDetection(unittest.TestCase):
    def test_exact_upscales_are_detected_exactly(self) -> None:
        for k in (2, 3, 4, 7, 14):
            with self.subTest(k=k):
                g = detect_grid(_upscale(_art(seed=k), k))
                self.assertTrue(g["reliable"], g)
                self.assertAlmostEqual(g["block"], k, delta=0.05)

    def test_smooth_image_has_no_reliable_grid(self) -> None:
        yy, xx = np.mgrid[0:256, 0:256]
        smooth = np.stack([xx, yy, (xx + yy) // 2], axis=-1).astype(np.uint8)
        self.assertFalse(detect_grid(smooth)["reliable"])
        self.assertEqual(estimate_block(smooth), 1.0)

    def test_resample_recovers_the_art_from_a_jittered_upscale(self) -> None:
        art = _art(20, 24, seed=3)
        # cell widths alternate 6 and 7 px (a 6.5 px model grid)
        widths_x = [6 + (i % 2) for i in range(24)]
        widths_y = [7 - (i % 2) for i in range(20)]
        big = np.repeat(np.repeat(art, widths_y, axis=0), widths_x, axis=1)
        g = detect_grid(big)
        self.assertTrue(g["reliable"])
        self.assertAlmostEqual(g["block"], 6.5, delta=0.3)
        xs, ys = grid_lines(big, g["block"], 1), grid_lines(big, g["block"], 0)
        native, _ = resample_grid(big, None, xs, ys)
        self.assertEqual(native.shape[:2], art.shape[:2])
        self.assertTrue((native == art).all())

    def test_calibration_raws(self) -> None:
        """T1-1 acceptance: 6.7, 6.8, 6.8, 4.3 (within 0.3) and no reliable grid for the repaint knight."""
        for name in ("portrait", "iso", "scene", "style_knight"):
            with self.subTest(raw=name):
                g = detect_grid(np.asarray(_raw(name)))
                self.assertTrue(g["reliable"], g)
                self.assertAlmostEqual(g["block"], MANIFEST["raws"][name]["native_block"], delta=0.3)
        self.assertFalse(detect_grid(np.asarray(_raw("repaint_knight")))["reliable"])


class TestComponentsAndKeying(unittest.TestCase):
    def test_label_components_connectivity(self) -> None:
        m = np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1]], dtype=bool)
        self.assertEqual(label_components(m, 4)[1], 3)
        self.assertEqual(label_components(m, 8)[1], 1)
        u = np.array([[1, 0, 1], [1, 0, 1], [1, 1, 1]], dtype=bool)
        labels, n = label_components(u, 4)
        self.assertEqual(n, 1)
        self.assertTrue((labels[u] == 1).all())

    def test_enclosed_background_gap_is_keyed(self) -> None:
        dist = np.ones((20, 20))
        dist[0:2] = dist[-2:] = 0.0
        dist[:, 0:2] = dist[:, -2:] = 0.0
        dist[8:12, 8:12] = 0.01  # the gap between two legs, enclosed by the sprite
        dist[14, 14] = 0.01  # a single near-background pixel: too small to key
        bg = key_mask(dist, 0.08)
        self.assertTrue(bg[9, 9])
        self.assertFalse(bg[14, 14])
        self.assertFalse(bg[5, 5])

    def test_ground_shadow_is_removed_but_the_body_stays(self) -> None:
        bg = (138, 119, 100)
        img = np.zeros((60, 60, 3), np.uint8)
        img[:] = bg
        op = np.zeros((60, 60), bool)
        img[10:52, 25:35] = (200, 200, 210)  # the figure
        op[10:52, 25:35] = True
        img[52:55, 10:50] = (60, 50, 42)  # a darker shade of the background, wider than the feet
        op[52:55, 10:50] = True
        sh = ground_shadow_mask(img, op, bg)
        self.assertTrue(sh[53, 12])
        self.assertFalse(sh[:52].any())

    def test_frame_is_found_and_sky_is_not_a_frame(self) -> None:
        a = _upscale(_art(30, 30, seed=5), 6)
        framed = np.pad(a, ((6, 6), (6, 6), (0, 0)), constant_values=255)
        fr = detect_frame(framed)
        self.assertEqual(sorted(fr["sides"]), ["bottom", "left", "right", "top"])
        self.assertEqual(fr["box"], (6, 6, 186, 186))
        sky = a.copy()
        sky[:20] = (40, 60, 120)
        self.assertEqual(detect_frame(sky)["sides"], [])


class TestQuantizeReduce(unittest.TestCase):
    def test_oklab_round_trip(self) -> None:
        rgb = np.array([[0, 0, 0], [255, 255, 255], [200, 40, 30], [12, 200, 90]], float)
        self.assertTrue(np.allclose(oklab_to_srgb(srgb_to_oklab(rgb)), rgb, atol=0.6))

    def test_reduction_keeps_a_one_pixel_dark_line(self) -> None:
        lab = srgb_to_oklab(np.array([[230, 220, 200], [20, 20, 30]], float))
        labels = np.zeros((30, 30), np.int32)
        labels[:, 13] = 1  # a 1 px ink line in a 30 px block: 3:1 keeps it
        out = reduce_labels(labels, lab, 10, 10)
        self.assertTrue((out[:, 4] == 1).all())
        self.assertTrue((out[:, :3] == 0).all())
        # a light 1 px line is not ink: it averages away
        lab2 = srgb_to_oklab(np.array([[20, 20, 30], [230, 220, 200]], float))
        self.assertTrue((reduce_labels(labels, lab2, 10, 10) == 0).all())

    def test_orphan_cleanup_keeps_contrast_details(self) -> None:
        lab = srgb_to_oklab(np.array([[200, 150, 120], [205, 152, 124], [10, 10, 10]], float))
        labels = np.zeros((7, 7), np.int32)
        labels[2, 2] = 1  # near-identical speck: noise
        labels[4, 4] = 2  # an eye: kept
        out = clean_orphan_labels(labels, lab)
        self.assertEqual(out[2, 2], 0)
        self.assertEqual(out[4, 4], 2)

    def test_clusters_map_to_palette_keeping_lightness_order(self) -> None:
        pal = np.array([[30, 30, 30], [120, 120, 120], [230, 230, 230]], np.uint8)
        cent = srgb_to_oklab(np.array([[40, 40, 40], [110, 110, 110], [200, 200, 200]], float))
        idx, err = map_clusters_to_palette(cent, np.ones(3), pal)
        self.assertEqual(list(idx), [0, 1, 2])
        self.assertTrue((err < 0.1).all())


class TestPixelizeRender(unittest.TestCase):
    def _sprite_render(self, k: int = 8, bg=(255, 0, 255), outline: bool = True) -> tuple[Image.Image, np.ndarray]:
        art = np.zeros((24, 16, 4), np.uint8)
        art[2:22, 4:12] = (180, 60, 50, 255)
        art[6:10, 5:11] = (240, 200, 170, 255)
        if outline:
            op = art[..., 3] > 0
            p = np.pad(op, 1)
            ring = ~op & (p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:])
            art[ring] = (20, 16, 24, 255)
        canvas = np.zeros((32, 32, 3), np.uint8)
        canvas[:] = bg
        rgba = _upscale(art, 1)
        sub = canvas[4:28, 8:24]
        m = rgba[..., 3] > 0
        sub[m] = rgba[..., :3][m]
        return Image.fromarray(_upscale(canvas, k)), art

    def test_native_grid_copy_is_exact(self) -> None:
        raw, art = self._sprite_render()
        im, info, ref = pixelize_render(raw, (16, 24), fit="region", region=(64, 32, 192, 224), transparent=True,
                                        colors=8, outline="auto", return_reference=True)
        self.assertEqual(info["block"], 8.0)
        self.assertEqual(info["reduction"], 1.0)
        self.assertEqual(info["grid_fit"], "native")
        self.assertFalse(info["outline_added"])  # the art outlines itself (BC7)
        out = np.asarray(im)
        self.assertTrue(((out[..., 3] > 0) == (art[..., 3] > 0)).all())
        self.assertGreater(fidelity(im, ref), 0.95)

    def test_outline_only_where_missing_in_darkest_color(self) -> None:
        raw, _ = self._sprite_render(outline=False)
        im, info = pixelize_render(raw, (32, 32), fit="subject", anchor="bottom", transparent=True, colors=8,
                                   outline="auto")
        self.assertTrue(info["outline_added"])
        out = np.asarray(im)
        self.assertNotEqual(tuple(out[out[..., 3] > 0][:, :3].min(axis=0)), (0, 0, 0))  # not pure black
        _, info_b = pixelize_render(raw, (32, 32), fit="subject", transparent=True, colors=8, outline="black")
        self.assertEqual(info_b["outline_color"], "#000000")

    def test_subject_fit_puts_feet_on_the_bottom_row_and_never_upsamples(self) -> None:
        raw, _ = self._sprite_render()
        im, info = pixelize_render(raw, (40, 40), fit="subject", anchor="bottom", transparent=True, colors=8)
        out = np.asarray(im)
        self.assertTrue(out[-1, :, 3].any())  # feet on the bottom row
        self.assertEqual(info["grid_fit"], "padded")  # 16x24 art pixels cannot fill 40x40: no upsample
        self.assertEqual(info["native_size"], [10, 22])  # the subject (with its own outline), in art pixels
        self.assertTrue(info["warnings"])

    def test_palette_mode_uses_palette_colors_and_reports_fit(self) -> None:
        raw, _ = self._sprite_render()
        pal = [(0, 0, 0), (200, 50, 40), (250, 210, 180), (90, 90, 200)]
        im, info = pixelize_render(raw, (16, 24), fit="region", region=(64, 32, 192, 224), transparent=True,
                                   palette=pal, colors=8)
        out = np.asarray(im)
        used = {tuple(int(v) for v in c) for c in out[out[..., 3] > 0][:, :3]}
        self.assertTrue(used <= set(pal), used)
        self.assertGreater(info["palette_fit"], 0.0)
        self.assertLess(info["palette_fit"], 0.12)

    def test_dither_defaults_off_and_only_lands_on_gradients(self) -> None:
        yy, xx = np.mgrid[0:256, 0:256]
        grad = np.stack([xx, xx // 2 + 40, 255 - xx], axis=-1).astype(np.uint8)
        grad[:, :64] = (200, 60, 60)  # a flat block: never dithered
        im, _ = pixelize_render(Image.fromarray(grad), (64, 64), colors=6)
        self.assertLess(checker_ratio(im), 0.01)
        dith, _ = pixelize_render(Image.fromarray(grad), (64, 64), colors=6, dither="bayer4")
        d = np.asarray(dith)
        self.assertEqual(len(np.unique(d[:, :12].reshape(-1, 4), axis=0)), 1)

    def test_tiles_wrap_without_new_colors(self) -> None:
        tile = Image.fromarray(np.dstack([_art(32, 32, seed=9), np.full((32, 32), 255, np.uint8)]), "RGBA")
        out = np.asarray(gen.make_tileable(tile))
        src_cols = {tuple(c) for c in np.asarray(tile).reshape(-1, 4)}
        self.assertTrue({tuple(c) for c in out.reshape(-1, 4)} <= src_cols)
        # every pair of neighbours across the wrap is a pair that sits side by side in the source
        src = np.asarray(tile)
        key = lambda a: [tuple(v) for v in a.reshape(-1, 4)]  # noqa: E731
        horiz = set(zip(key(src[:, :-1]), key(src[:, 1:])))
        vert = set(zip(key(src[:-1]), key(src[1:])))
        wrap_x = list(zip(key(out[:, -1]), key(out[:, 0])))
        wrap_y = list(zip(key(out[-1]), key(out[0])))
        self.assertGreaterEqual(sum(p in horiz for p in wrap_x) / len(wrap_x), 0.9)
        self.assertGreaterEqual(sum(p in vert for p in wrap_y) / len(wrap_y), 0.9)


class TestCalibrationRaws(unittest.TestCase):
    """T1-6 acceptance on real renders."""

    @staticmethod
    def _region(raw: Image.Image, draft_size: tuple[int, int]) -> tuple[int, int, int, int]:
        side = max(draft_size)
        k = max(1, round(1024 / side))
        ox, oy = ((side - draft_size[0]) // 2) * k, ((side - draft_size[1]) // 2) * k
        return ox, oy, ox + draft_size[0] * k, oy + draft_size[1] * k

    def test_gaps_between_the_legs_are_transparent(self) -> None:
        for name, size in (("repaint_knight", (64, 72)), ("wolf", (80, 56))):
            with self.subTest(raw=name):
                raw = _raw(name)
                im, info = pixelize_render(raw, size, fit="region", region=self._region(raw, size), transparent=True,
                                           key_color=tuple(MANIFEST["raws"][name]["key"]), colors=16, outline="auto")
                out = np.asarray(im)
                bg = srgb_to_oklab(np.array([int(info["bg_color"][i:i + 2], 16) for i in (1, 3, 5)], float))
                lab = srgb_to_oklab(out[..., :3].astype(float))
                near = (out[..., 3] > 0) & (np.sqrt(((lab - bg) ** 2).sum(-1)) < 0.1)
                self.assertEqual(int(near.sum()), 0)

    def test_portrait_loses_its_white_frame(self) -> None:
        im, info = pixelize_render(_raw("portrait"), (96, 96), colors=32)
        self.assertEqual(sorted(info["frame_sides"]), ["bottom", "left", "right", "top"])
        top = np.asarray(im)[0, :, :3].astype(int)
        self.assertLess(top.mean(), 120)  # the dark background, not the white frame


if __name__ == "__main__":
    unittest.main()
