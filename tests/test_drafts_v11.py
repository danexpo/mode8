"""Shaded pose blockouts (round 1, track T2): sizes, mirrors, ground line, value structure,
palette locking, light direction and drafts made from a concept image."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from mode8 import drafts as D
from mode8.drafts import (
    ARCHETYPE_INFO,
    ARCHETYPES,
    DRAFT_SIZES,
    LEGACY_SIZES,
    draft_from_image,
    draft_ramps,
    make_draft,
    make_draft_from_image,
    make_draft_image,
)
from mode8.errors import InputError
from mode8.lint import add_outer_outline, lint_image
from mode8.ramps import oklab, oklch

REPO = Path(__file__).resolve().parents[1]
PALETTES = sorted(str(p) for p in (REPO / "mode8" / "palettes").glob("*.gpl"))
MIRRORS = [(a, ARCHETYPE_INFO[a]["mirror_of"]) for a in ARCHETYPES if ARCHETYPE_INFO[a]["mirror_of"]]
FLOATING = {"flyer", "starfighter", "portrait_bust"}
# archetypes that are characters or creatures (the 8-color / 3-value rules apply to these)
FIGURES = [a for a in ARCHETYPES if not a.startswith("isometric") and a != "shrine"]


def _opaque(im):
    a = np.asarray(im.convert("RGBA"))
    return a[..., 3] == 255, a


def _colors(im):
    m, a = _opaque(im)
    return {tuple(int(v) for v in c) for c in a[m][:, :3]}


def _orphans(im) -> tuple[int, int]:
    m, a = _opaque(im)
    a = a.astype(np.int64)
    key = np.where(m, (a[..., 0] << 16) | (a[..., 1] << 8) | a[..., 2], -1)
    H, W = key.shape
    pad = np.pad(key, 1, constant_values=-2)
    same = np.zeros((H, W), int)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx or dy:
                same += pad[1 + dy:1 + dy + H, 1 + dx:1 + dx + W] == key
    return int((m & (same == 0)).sum()), int(m.sum())


class TestRegistry(unittest.TestCase):
    def test_twenty_archetypes_with_documented_info(self):
        self.assertEqual(len(ARCHETYPES), 20)
        self.assertEqual(set(ARCHETYPE_INFO), set(ARCHETYPES))
        for a in ARCHETYPES:
            info = ARCHETYPE_INFO[a]
            self.assertEqual(tuple(info["size"]), DRAFT_SIZES[a])
            self.assertEqual(tuple(info["legacy_size"]), LEGACY_SIZES[a])
            self.assertTrue(info["proportions"] and info["subject"] and info["view"], a)

    def test_default_sizes_grow_and_legacy_sizes_are_v1(self):
        self.assertEqual(DRAFT_SIZES["knight_right"], (64, 72))
        self.assertEqual(LEGACY_SIZES["knight_right"], (32, 36))
        self.assertEqual(DRAFT_SIZES["slime"], (48, 40))
        self.assertEqual(LEGACY_SIZES["boss_quadruped_left"], (72, 72))
        for a in ARCHETYPES:
            self.assertGreater(DRAFT_SIZES[a][0] * DRAFT_SIZES[a][1], LEGACY_SIZES[a][0] * LEGACY_SIZES[a][1], a)

    def test_unknown_archetype_names_param(self):
        with self.assertRaises(InputError) as ctx:
            make_draft_image("dragon")
        self.assertEqual(ctx.exception.extra.get("param"), "archetype")


class TestBlockoutContract(unittest.TestCase):
    def test_every_archetype_default_and_legacy_size(self):
        for a in ARCHETYPES:
            for size in (None, LEGACY_SIZES[a]):
                with self.subTest(archetype=a, size=size):
                    im = make_draft_image(a, None, size)
                    self.assertEqual(im.size, size or DRAFT_SIZES[a])
                    m, arr = _opaque(im)
                    self.assertTrue(set(np.unique(arr[..., 3])) <= {0, 255})
                    self.assertNotIn((0, 0, 0), _colors(im))
                    # transparent 1px border so the outer outline fits inside the canvas
                    self.assertFalse(m[0].any() or m[-1].any() or m[:, 0].any() or m[:, -1].any())
                    if a not in FLOATING:
                        rows = np.nonzero(m.any(axis=1))[0]
                        self.assertEqual(rows[-1], im.height - 2, "standing on the last row inside the border")

    def test_legacy_size_is_drawn_not_resampled(self):
        small = make_draft_image("knight_right", None, LEGACY_SIZES["knight_right"])
        big = make_draft_image("knight_right")
        nearest = big.resize(small.size, Image.NEAREST)
        self.assertNotEqual(small.tobytes(), nearest.tobytes())

    def test_mirrored_pairs_are_pixel_mirrors(self):
        for left_or_right, base in MIRRORS:
            for size in (None, LEGACY_SIZES[base]):
                a = make_draft_image(base, None, size)
                b = make_draft_image(left_or_right, None, size)
                self.assertEqual(b.tobytes(), a.transpose(Image.FLIP_LEFT_RIGHT).tobytes(), left_or_right)

    def test_any_size_renders(self):
        for size in ((24, 24), (100, 60), (130, 150)):
            im = make_draft_image("adventurer_right", None, size)
            self.assertEqual(im.size, size)
            self.assertGreater(_opaque(im)[0].sum(), 0.15 * size[0] * size[1])


class TestValueStructure(unittest.TestCase):
    def test_figures_have_eight_colors_and_three_values_per_major_material(self):
        for a in FIGURES:
            with self.subTest(archetype=a):
                im = make_draft_image(a)
                self.assertGreaterEqual(len(_colors(im)), 8)
                drawing = D._TABLE[a][0]
                role_idx, tone, names = D._render_cached(drawing, *DRAFT_SIZES[a])
                area = (role_idx >= 0).sum()
                for r, name in enumerate(names):
                    m = role_idx == r
                    if m.sum() >= 0.12 * area:
                        self.assertGreaterEqual(len(np.unique(tone[m])), 3, f"{a}: {name} needs 3 values")

    def test_color_budget_and_no_rare_colors(self):
        # P7: at most 16 colors per sprite (32 per portrait), every color covers at least 4 px
        for pal in (None, "nes_master_gothic", "nes_crimson_hero"):
            for a in ARCHETYPES:
                for size in (None, LEGACY_SIZES[a]):
                    m, arr = _opaque(make_draft_image(a, pal, size))
                    cols, cnt = np.unique(arr[m][:, :3], axis=0, return_counts=True)
                    self.assertLessEqual(len(cols), 32 if a == "portrait_bust" else 16, (pal, a, size))
                    self.assertGreaterEqual(int(cnt.min()), 4, (pal, a, size))

    def test_no_stray_pixels_at_default_size(self):
        for a in ARCHETYPES:
            o, n = _orphans(make_draft_image(a))
            self.assertLessEqual(o / n, 0.008, f"{a}: {o} isolated pixels of {n}")

    def test_light_comes_from_the_top_left(self):
        # Pixels on the up/left silhouette edge are lighter on average than pixels on the down/right edge.
        for a in ARCHETYPES:
            if ARCHETYPE_INFO[a]["mirror_of"]:
                continue
            m, arr = _opaque(make_draft_image(a))
            L = oklab(arr[..., :3].astype(float))[..., 0]
            up_left = m & ~np.roll(m, 1, 0) | m & ~np.roll(m, 1, 1)
            down_right = m & ~np.roll(m, -1, 0) | m & ~np.roll(m, -1, 1)
            lit, dark = L[up_left & ~down_right].mean(), L[down_right & ~up_left].mean()
            self.assertGreater(lit, dark + 0.03, f"{a}: lit {lit:.3f} vs shadow {dark:.3f}")

    def test_default_ramps_are_neutral_not_red_and_mustard(self):
        r = draft_ramps(None)
        L, C, h = oklch(np.array(r["cloth"][2], float))
        self.assertTrue(200 <= h <= 290 and C < 0.09, (C, h))
        for a in ("knight_right", "humanoid_right", "adventurer_right", "topdown_hero"):
            m, arr = _opaque(make_draft_image(a))
            lch = oklch(arr[m][:, :3].astype(float))
            red = ((lch[:, 2] < 40) | (lch[:, 2] > 340)) & (lch[:, 1] > 0.12)
            self.assertLess(red.mean(), 0.05, a)

    def test_default_ramps_step_in_value_and_shift_hue(self):
        r = draft_ramps(None)
        for role in ("skin", "cloth", "metal", "leather", "hair"):
            L = oklab(np.array(r[role], float))[:, 0]
            steps = np.diff(L)
            self.assertTrue(((steps >= 0.05) & (steps <= 0.26)).all(), (role, steps))


class TestPalettes(unittest.TestCase):
    def test_palette_locked_and_lint_clean_on_every_bundled_palette(self):
        for pal in PALETTES:
            allowed = {tuple(int(v) for v in c) for c in D._ramp_from_palette(pal)}  # noqa: F841 (smoke)
            for a in ARCHETYPES:
                with self.subTest(palette=Path(pal).stem, archetype=a):
                    im = make_draft_image(a, pal)
                    lint = lint_image(im, size=DRAFT_SIZES[a], palette=pal)
                    self.assertTrue(lint["pass"], lint["errors"])
                    self.assertTrue(lint_image(add_outer_outline(im), size=DRAFT_SIZES[a], palette=pal)["pass"])
                    self.assertNotIn((0, 0, 0), _colors(im))

    def test_ramps_by_material_name(self):
        r = draft_ramps("nes_master_gothic")
        self.assertEqual(set(r), set(D.ROLES))
        for role, cols in r.items():
            self.assertEqual(len(cols), 5, role)
            Ls = oklab(np.array(cols, float))[:, 0]
            self.assertTrue((np.diff(Ls) >= -1e-9).all(), f"{role} ramp is dark -> light")
        # hair never collapses onto skin (a bald hero) when the palette can tell them apart
        r = draft_ramps("nes_crimson_hero")
        self.assertNotEqual(r["hair"][2], r["skin"][2])

    def test_make_draft_writes_png_and_report(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "sub" / "k.png"
            res = make_draft("knight_left", str(out), palette_path="nes_master_gothic")
            self.assertEqual(res, {"out": str(out), "archetype": "knight_left", "size": [64, 72]})
            with Image.open(out) as im:
                self.assertEqual(im.convert("RGBA").tobytes(), make_draft_image("knight_left", "nes_master_gothic").tobytes())
            res = make_draft("slime", str(out), size=LEGACY_SIZES["slime"])
            self.assertEqual(res["size"], [24, 20])


def _concept(bg=(138, 119, 100), shadow=True, size=(400, 480)):
    """A flat-background concept render: two-legged figure with a background gap between the legs,
    a dark ground shadow under the feet and grey armor close to the background in lightness."""
    W, H = size
    a = np.zeros((H, W, 3), np.uint8)
    a[:] = bg
    if shadow:
        a[440:452, 80:330] = (96, 84, 72)          # baked ground shadow, background hue, darker
    a[60:140, 170:240] = (205, 210, 220)            # head (light steel)
    a[140:300, 140:270] = (118, 120, 128)           # torso (mid grey, near the bg lightness)
    a[150:290, 140:146] = (30, 30, 40)              # dark outline strip
    a[300:446, 150:190] = (110, 112, 120)           # left leg
    a[300:446, 220:260] = (110, 112, 120)           # right leg  (gap 190..220 shows the background)
    a[436:446, 140:195] = (60, 50, 45)              # boots
    a[436:446, 215:270] = (60, 50, 45)
    a[180:200, 270:360] = (230, 230, 236)           # sword blade
    return Image.fromarray(a, "RGB")


class TestDraftFromImage(unittest.TestCase):
    def test_keys_crops_and_drops_the_ground_shadow(self):
        im, info = make_draft_from_image(_concept(), (48, 54))
        self.assertEqual(im.size, (48, 54))
        m, arr = _opaque(im)
        self.assertTrue(set(np.unique(arr[..., 3])) <= {0, 255})
        self.assertFalse(m[0].any() or m[-1].any() or m[:, 0].any() or m[:, -1].any())
        rows = np.nonzero(m.any(axis=1))[0]
        self.assertEqual(rows[-1], 52, "feet on the last row inside the border")
        self.assertGreater(info["shadow_px"], 0)
        # the shadow was wider than the boots: the bottom row is only boots, not a 30-px bar
        self.assertLess(m[52].sum(), 0.75 * (m.any(axis=0)).sum())
        # the gap between the legs stays transparent
        lower = m[rows[-1] - 6]
        runs = np.diff(np.concatenate([[0], lower.astype(int), [0]]))
        self.assertGreaterEqual((runs == 1).sum(), 2, "two separate legs")
        # the mid-grey torso survives although it is close to the background
        self.assertGreater(m[20:30].sum(), 40)
        self.assertLessEqual(len(_colors(im)), 16)
        self.assertNotIn((0, 0, 0), _colors(im))
        self.assertEqual(info["background"], "#8a7764")

    def test_palette_and_color_count(self):
        im, _ = make_draft_from_image(_concept(), (32, 36), palette="nes_master_gothic")
        from mode8.pixelize import load_palette_set, resolve_palette

        self.assertLessEqual(_colors(im), load_palette_set(resolve_palette("nes_master_gothic")))
        im, info = make_draft_from_image(_concept(shadow=False), (40, 48), colors=6)
        self.assertLessEqual(len(_colors(im)), 6)
        self.assertEqual(info["shadow_px"], 0)

    def test_transparent_source_uses_alpha_and_file_wrapper(self):
        rgba = np.zeros((100, 80, 4), np.uint8)
        rgba[10:90, 20:60] = (90, 120, 200, 255)
        rgba[60:90, 35:45, 3] = 0   # a notch between the legs
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "c.png"
            Image.fromarray(rgba, "RGBA").save(src)
            res = draft_from_image(str(src), str(Path(td) / "d.png"), (20, 24))
            self.assertEqual(res["size"], [20, 24])
            self.assertIsNone(res["background"])
            with Image.open(res["out"]) as im:
                m, _ = _opaque(im)
            self.assertEqual(im.size, (20, 24))
            self.assertEqual(np.nonzero(m.any(axis=1))[0][-1], 22)

    def test_errors_name_params(self):
        with self.assertRaises(InputError) as ctx:
            make_draft_from_image(Image.new("RGB", (50, 50), (10, 200, 10)), (16, 16))
        self.assertEqual(ctx.exception.extra.get("param"), "image")
        with self.assertRaises(InputError) as ctx:
            make_draft_from_image(_concept(), None)
        self.assertEqual(ctx.exception.extra.get("param"), "size")
        with self.assertRaises(InputError) as ctx:
            make_draft_from_image("/nonexistent/x.png", (16, 16))
        self.assertEqual(ctx.exception.extra.get("param"), "image")


if __name__ == "__main__":
    unittest.main()
