"""Tests for mode8.quality (advisory pixel-art quality linter)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from mode8.drafts import make_draft_image
from mode8.pixelize import srgb_to_oklab
from mode8.quality import QUALITY_RULES, check_quality, check_quality_file, staircase_kinks
from mode8.tile import TILE_KINDS, generate_tile_image

REPO_ROOT = Path(__file__).resolve().parent.parent
HERO_PAL = str(REPO_ROOT / "mode8" / "palettes" / "nes_crimson_hero.gpl")  # BC12: artkit/ is gone

FILL = (180, 90, 60, 255)
SPECK = (240, 220, 120, 255)
BLACK = (0, 0, 0, 255)
CLEAR = (0, 0, 0, 0)


def mask_image(mask: np.ndarray, color=FILL) -> Image.Image:
    h, w = mask.shape
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[mask] = color
    return Image.fromarray(arr, "RGBA")


def fill_below(top: list[int], h: int) -> np.ndarray:
    """A solid silhouette whose top profile is `top[x]` (filled down to the bottom row)."""
    m = np.zeros((h, len(top)), dtype=bool)
    for x, y in enumerate(top):
        m[y:, x] = True
    return m


def staircase_top(run_lengths: list[int], start_y: int, step: int = -1) -> list[int]:
    top: list[int] = []
    y = start_y
    for n in run_lengths:
        top.extend([y] * n)
        y += step
    return top


def midpoint_circle(r: int, filled: bool) -> np.ndarray:
    n = 2 * r + 5
    c = r + 2
    m = np.zeros((n, n), dtype=bool)
    x, y, d = 0, r, 1 - r
    while x <= y:
        for a, b in ((x, y), (y, x), (-x, y), (-y, x), (x, -y), (y, -x), (-x, -y), (-y, -x)):
            m[c + b, c + a] = True
        if d < 0:
            d += 2 * x + 3
        else:
            d += 2 * (x - y) + 5
            y -= 1
        x += 1
    if filled:
        for row in range(n):
            xs = np.nonzero(m[row])[0]
            if len(xs):
                m[row, xs.min() : xs.max() + 1] = True
    return m


class StaircaseKinkTests(unittest.TestCase):
    def test_regular_and_smooth_run_sequences_have_no_kinks(self) -> None:
        self.assertEqual(staircase_kinks([2, 2, 2, 2], [1, 1, 1]), [])
        self.assertEqual(staircase_kinks([1, 1, 1, 1], [-1, -1, -1]), [])
        self.assertEqual(staircase_kinks([4, 2, 1, 1, 2, 4], [1] * 5), [])
        self.assertEqual(staircase_kinks([1, 2, 3, 5, 8], [1] * 4), [])  # monotonic acceleration

    def test_spikes_and_dips_are_kinks(self) -> None:
        self.assertEqual(staircase_kinks([3, 1, 3], [1, 1]), [1])
        self.assertEqual(staircase_kinks([1, 4, 1], [-1, -1]), [1])
        self.assertEqual(staircase_kinks([2, 2, 5, 2, 2, 2], [1] * 5), [2])

    def test_direction_change_or_big_jump_is_not_a_staircase_kink(self) -> None:
        self.assertEqual(staircase_kinks([3, 1, 3], [1, -1]), [])
        self.assertEqual(staircase_kinks([3, 1, 3], [2, 2]), [])
        self.assertEqual(staircase_kinks([5], []), [])
        self.assertEqual(staircase_kinks([], []), [])


class JaggiesTests(unittest.TestCase):
    def test_clean_two_to_one_line_has_no_kinks(self) -> None:
        top = staircase_top([2] * 8, start_y=9)
        res = check_quality(mask_image(fill_below(top, 14)), rules=["jaggies"])
        self.assertEqual(res["metrics"]["jaggy_kinks"], 0)
        # The same staircase drawn as a 1 px thin line (seen by both top and bottom profiles).
        thin = np.zeros((14, 16), dtype=bool)
        for x, y in enumerate(top):
            thin[y, x] = True
        self.assertEqual(check_quality(mask_image(thin), rules=["jaggies"])["metrics"]["jaggy_kinks"], 0)

    def test_clean_one_to_one_diagonal_and_steep_line_have_no_kinks(self) -> None:
        diag = np.eye(12, dtype=bool)
        self.assertEqual(check_quality(mask_image(diag), rules=["jaggies"])["metrics"]["jaggy_kinks"], 0)
        steep = np.zeros((16, 8), dtype=bool)
        for y in range(16):
            steep[y, y // 2] = True  # 1:2 line, seen as 2-runs by the left/right profiles
        self.assertEqual(check_quality(mask_image(steep), rules=["jaggies"])["metrics"]["jaggy_kinks"], 0)

    def test_midpoint_circles_have_no_kinks(self) -> None:
        for r in range(1, 25):
            for filled in (False, True):
                res = check_quality(mask_image(midpoint_circle(r, filled)), rules=["jaggies"])
                self.assertEqual(res["metrics"]["jaggy_kinks"], 0, f"r={r} filled={filled}")

    def test_hand_built_3_1_3_kink_is_counted_once_with_exact_coordinates(self) -> None:
        top = staircase_top([3, 1, 3], start_y=10)  # y = 10,10,10, 9, 8,8,8
        self.assertEqual(top, [10, 10, 10, 9, 8, 8, 8])
        im = mask_image(fill_below(top, 14))
        res = check_quality(im, rules=["jaggies"])
        self.assertEqual(res["metrics"]["jaggy_kinks"], 1)
        self.assertTrue(res["pass"])  # 1 kink is within the default allowance max(1, (7 + 14) // 32)
        strict = check_quality(im, rules=["jaggies"], max_jaggy_kinks=0)
        self.assertFalse(strict["pass"])
        (issue,) = strict["issues"]
        self.assertEqual(issue["rule"], "jaggies")
        self.assertEqual(issue["severity"], "warn")
        self.assertEqual(issue["count"], 1)
        self.assertEqual(issue["pixels"], [[3, 9]])

    def test_spike_run_on_long_diagonal_reports_every_run_pixel(self) -> None:
        top = staircase_top([1, 1, 1, 4, 1, 1, 1], start_y=10)
        res = check_quality(mask_image(fill_below(top, 14)), rules=["jaggies"], max_jaggy_kinks=0)
        self.assertEqual(res["metrics"]["jaggy_kinks"], 1)
        self.assertEqual(res["issues"][0]["pixels"], [[3, 7], [4, 7], [5, 7], [6, 7]])

    def test_default_threshold_scales_with_size(self) -> None:
        # Four separate 3,1,3 kinks side by side, separated by empty columns.
        seg = staircase_top([3, 1, 3], start_y=10)
        top = seg + [None] + seg + [None] + seg + [None] + seg
        m = np.zeros((14, len(top)), dtype=bool)
        for x, y in enumerate(top):
            if y is not None:
                m[y:, x] = True
        res = check_quality(mask_image(m), rules=["jaggies"])
        self.assertEqual(res["metrics"]["jaggy_kinks"], 4)
        self.assertFalse(res["pass"])  # 4 > max(1, (31 + 14) // 32) == 1
        self.assertTrue(check_quality(mask_image(m), rules=["jaggies"], max_jaggy_kinks=4)["pass"])


class OrphanTests(unittest.TestCase):
    def _block(self) -> np.ndarray:
        arr = np.zeros((20, 20, 4), dtype=np.uint8)
        arr[1:19, 1:19] = FILL
        # #000000 outer outline around the block must never count.
        arr[0, :] = BLACK
        arr[19, :] = BLACK
        arr[:, 0] = BLACK
        arr[:, 19] = BLACK
        return arr

    def test_clean_block_has_no_orphans(self) -> None:
        res = check_quality(Image.fromarray(self._block(), "RGBA"), rules=["orphan_pixels"])
        self.assertEqual(res["metrics"]["orphan_pixels"], 0)
        self.assertEqual(res["metrics"]["orphan_ratio"], 0.0)
        self.assertTrue(res["pass"])

    def test_injected_specks_are_counted_with_exact_coordinates(self) -> None:
        arr = self._block()
        specks = [(3, 2), (10, 4), (16, 9), (5, 14), (12, 17)]
        for x, y in specks:
            arr[y, x] = SPECK
        arr[8, 8] = BLACK  # an isolated interior black pixel is excluded too
        res = check_quality(Image.fromarray(arr, "RGBA"), rules=["orphan_pixels"])
        self.assertEqual(res["metrics"]["orphan_pixels"], len(specks))
        self.assertAlmostEqual(res["metrics"]["orphan_ratio"], round(5 / (18 * 18 - 1), 4))
        (issue,) = res["issues"]
        self.assertEqual(issue["rule"], "orphan_pixels")
        self.assertEqual(issue["count"], 5)
        expected = sorted(([x, y] for x, y in specks), key=lambda p: (p[1], p[0]))
        self.assertEqual(issue["pixels"], expected)

    def test_same_color_pair_is_not_orphaned_and_ratio_threshold_applies(self) -> None:
        arr = self._block()
        arr[5, 5] = SPECK
        arr[6, 6] = SPECK  # diagonal neighbour of the same color: 8-connected, not orphans
        arr[12, 12] = SPECK
        res = check_quality(Image.fromarray(arr, "RGBA"), rules=["orphan_pixels"])
        self.assertEqual(res["metrics"]["orphan_pixels"], 1)
        # 1/324 is under the default limits (round 2: the gate's 10% overall and 0.5% inside flat regions)
        self.assertTrue(res["pass"])
        strict = check_quality(Image.fromarray(arr, "RGBA"), rules=["orphan_pixels"], max_orphan_ratio=0.0)
        self.assertEqual(strict["issues"][0]["pixels"], [[12, 12]])

    def test_pixel_list_is_capped(self) -> None:
        arr = np.zeros((32, 32, 4), dtype=np.uint8)
        arr[::2, ::2] = FILL  # 256 isolated pixels
        res = check_quality(Image.fromarray(arr, "RGBA"), rules=["orphan_pixels"])
        self.assertEqual(res["metrics"]["orphan_pixels"], 256)
        self.assertEqual(res["issues"][0]["count"], 256)
        self.assertEqual(len(res["issues"][0]["pixels"]), 64)


class RampHarmonyTests(unittest.TestCase):
    A = (120, 120, 200)
    B = (123, 122, 205)

    def test_fixture_colors_are_about_0_01_apart(self) -> None:
        lab = srgb_to_oklab(np.array([self.A, self.B], dtype=float))
        d = float(np.linalg.norm(lab[0] - lab[1]))
        self.assertGreater(d, 0.008)
        self.assertLess(d, 0.012)

    def test_near_duplicate_colors_in_image(self) -> None:
        arr = np.zeros((8, 8, 4), dtype=np.uint8)
        arr[:, :4] = self.A + (255,)
        arr[:, 4:] = self.B + (255,)
        res = check_quality(Image.fromarray(arr, "RGBA"), rules=["ramp_harmony"])
        self.assertGreaterEqual(res["metrics"]["near_duplicate_pairs"], 1)
        (issue,) = res["issues"]
        self.assertEqual(issue["rule"], "ramp_harmony")
        self.assertEqual(issue["severity"], "warn")
        self.assertEqual(issue["pairs"][0][:2], ["#7878c8", "#7b7acd"])
        self.assertTrue(issue["pixels"])

    def test_supplied_palette_grades_only_used_colors(self) -> None:
        # v1.0.1: a palette's unused near-duplicate entries are not the sprite's fault.
        im = Image.new("RGBA", (8, 8), self.A + (255,))
        pal = np.array([[0, 0, 0], list(self.A), list(self.B)], dtype=np.uint8)
        res = check_quality(im, palette=pal, rules=["ramp_harmony"])
        self.assertEqual(res["metrics"]["near_duplicate_pairs"], 0)
        self.assertTrue(res["pass"])
        arr = np.zeros((8, 8, 4), dtype=np.uint8)
        arr[:, :4] = self.A + (255,)
        arr[:, 4:] = self.B + (255,)
        both = check_quality(Image.fromarray(arr, "RGBA"), palette=pal, rules=["ramp_harmony"])
        self.assertGreaterEqual(both["metrics"]["near_duplicate_pairs"], 1)
        self.assertFalse(both["pass"])

    def test_bundled_palette_name_is_accepted(self) -> None:
        im = Image.new("RGBA", (4, 4), (255, 255, 255, 255))
        res = check_quality(im, palette="gameboy_dmg", rules=["ramp_harmony"])
        self.assertGreaterEqual(res["metrics"]["ramp_count"], 1)

    def test_ramp_steps_muddy_and_gap(self) -> None:
        arr = np.zeros((8, 12, 4), dtype=np.uint8)
        arr[:, :4] = (40, 40, 40, 255)
        arr[:, 4:8] = (230, 230, 230, 255)  # huge lightness jump -> missing midtone
        arr[:, 8:] = (236, 236, 236, 255)  # tiny jump -> muddy
        res = check_quality(Image.fromarray(arr, "RGBA"), rules=["ramp_harmony"])
        self.assertEqual(res["metrics"]["ramp_count"], 1)
        self.assertEqual(res["metrics"]["ramp_issues"], 2)
        kinds = sorted(s["kind"] for s in res["issues"][0]["steps"])
        self.assertEqual(kinds, ["gap", "muddy"])

    def test_even_ramp_is_harmonious(self) -> None:
        greys = [(60, 60, 60), (100, 100, 100), (140, 140, 140), (180, 180, 180)]
        arr = np.zeros((8, 16, 4), dtype=np.uint8)
        for i, c in enumerate(greys):
            arr[:, i * 4 : (i + 1) * 4] = c + (255,)
        res = check_quality(Image.fromarray(arr, "RGBA"), rules=["ramp_harmony"])
        self.assertEqual(res["metrics"]["ramp_count"], 1)
        self.assertEqual(res["metrics"]["ramp_issues"], 0)
        self.assertTrue(res["pass"])

    def test_rare_colors_need_64_opaque_pixels(self) -> None:
        arr = np.zeros((8, 8, 4), dtype=np.uint8)
        arr[:] = FILL
        arr[3, 3] = SPECK
        res = check_quality(Image.fromarray(arr, "RGBA"), rules=["ramp_harmony"])
        self.assertEqual(res["metrics"]["rare_colors"], 1)
        small = check_quality(Image.fromarray(arr[:4, :4].copy(), "RGBA"), rules=["ramp_harmony"])
        self.assertEqual(small["metrics"]["rare_colors"], 0)

    def test_black_is_never_a_ramp_color(self) -> None:
        im = Image.new("RGBA", (8, 8), BLACK)
        res = check_quality(im)
        self.assertEqual(res["metrics"]["ramp_count"], 0)
        self.assertEqual(res["metrics"]["orphan_pixels"], 0)


class EdgeCaseAndApiTests(unittest.TestCase):
    def _assert_shape(self, res: dict) -> None:
        self.assertEqual(
            set(res["metrics"]),
            {"orphan_pixels", "orphan_ratio", "flat_orphan_ratio", "jaggy_kinks", "ramp_count", "ramp_issues",
             "near_duplicate_pairs", "rare_colors"},  # round 2: + flat_orphan_ratio (specks in flat regions)
        )
        self.assertTrue(res["score_experimental"])
        self.assertGreaterEqual(res["score"], 0.0)
        self.assertLessEqual(res["score"], 10.0)
        self.assertEqual(res["pass"], not res["issues"])
        for issue in res["issues"]:
            self.assertEqual(issue["severity"], "warn")
            self.assertIn(issue["rule"], QUALITY_RULES)
            self.assertLessEqual(len(issue["pixels"]), 64)
            self.assertTrue(all(len(p) == 2 for p in issue["pixels"]))

    def test_empty_and_tiny_images(self) -> None:
        for im in (
            Image.new("RGBA", (0, 0)),
            Image.new("RGBA", (5, 0)),
            Image.new("RGBA", (1, 1), CLEAR),
            Image.new("RGBA", (1, 1), BLACK),
            Image.new("RGBA", (1, 1), FILL),
            Image.new("RGB", (1, 1), (10, 200, 30)),
            Image.new("P", (3, 3)),
            Image.new("RGBA", (16, 16), CLEAR),
        ):
            res = check_quality(im)
            self._assert_shape(res)
            self.assertEqual(res["metrics"]["jaggy_kinks"], 0)
        empty = check_quality(Image.new("RGBA", (0, 0)))
        self.assertTrue(empty["pass"])
        self.assertEqual(empty["score"], 10.0)
        one = check_quality(Image.new("RGBA", (1, 1), FILL))
        self.assertEqual(one["metrics"]["orphan_pixels"], 1)
        self.assertEqual(one["metrics"]["orphan_ratio"], 1.0)
        self.assertEqual(one["metrics"]["ramp_count"], 1)

    def test_rule_selection_and_validation(self) -> None:
        self.assertEqual(QUALITY_RULES, ("orphan_pixels", "jaggies", "ramp_harmony"))
        im = Image.new("RGBA", (1, 1), FILL)
        self.assertEqual(check_quality(im)["rules"], list(QUALITY_RULES))
        only = check_quality(im, rules=("jaggies",))
        self.assertEqual(only["rules"], ["jaggies"])
        self.assertEqual(only["metrics"]["orphan_pixels"], 0)
        self.assertEqual(only["metrics"]["ramp_count"], 0)
        self.assertTrue(only["pass"])
        with self.assertRaises(ValueError):
            check_quality(im, rules=["orphans"])
        with self.assertRaises(ValueError):
            check_quality(im, max_jaggy_kinks=-1)
        with self.assertRaises(ValueError):
            check_quality(im, max_orphan_ratio=-0.1)

    def test_check_quality_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "speck.png"
            arr = np.zeros((10, 10, 4), dtype=np.uint8)
            arr[:] = FILL
            arr[4, 6] = SPECK
            Image.fromarray(arr, "RGBA").save(path)
            res = check_quality_file(str(path), max_orphan_ratio=0.0)
            self.assertEqual(res["path"], str(path))
            self.assertEqual(res["issues"][0]["pixels"], [[6, 4]])
            self.assertEqual(res, {**check_quality(Image.open(path), max_orphan_ratio=0.0), "path": str(path)})


# Baseline metrics for every tile kind on its default colors (hud_portrait from the crimson hero draft).
# Golden quality metrics per tile kind (default palette), recomputed for the BC11 redraw: terrain from named
# ramps, 8 side-view kinds, props without single-pixel ornaments (orphan pixels dropped from up to 21 to <= 4).
# Round 2 (T3): weighted terrain variants (grass, dirt, water, scifi_panel lose their orphans), redrawn stairs,
# torch, sconce and whips (T3-3: tread nosing, rivets, ring highlights), and the new kinds. Props are measured
# with outline="black": check_quality ignores a #000000 contour, and the default D5 contour (the palette's
# darkest color) is the same drawing with only the contour recolored (test_terrain_v11 asserts that).
# Round 2 wave B (B-T9): the prop redraws keep a 1 px contour margin and draw details as clusters: stairs, torch,
# sconce, whips, rock, flower, iso_crate and wall_light lose their isolated pixels (orphans 0); tree_small's crown
# steps in even runs (6 jaggy kinks -> 0); iso_house's eave moves 1 px in (2 kinks -> 1).
TILE_BASELINES = {
    "brick": (0, 0, 1, 0, 0, 0),
    "platform": (0, 0, 2, 0, 0, 0),
    "stair_up": (0, 0, 2, 0, 0, 0),
    "stair_down": (0, 0, 2, 0, 0, 0),
    "sconce": (0, 0, 4, 0, 0, 1),
    "gate": (0, 0, 3, 0, 0, 0),
    "signpost": (0, 2, 3, 0, 0, 0),
    "whip": (0, 0, 2, 1, 0, 1),
    "whip_power": (0, 1, 3, 1, 0, 0),
    "knife": (0, 1, 3, 0, 0, 1),
    "flask": (0, 2, 3, 1, 0, 2),
    "shard": (0, 0, 1, 0, 0, 0),
    "heart": (0, 0, 1, 0, 0, 0),
    "hud_portrait": (0, 0, 3, 0, 0, 0),
    "sword": (0, 1, 3, 0, 0, 0),
    "potion": (0, 0, 3, 2, 0, 2),
    "gem": (0, 0, 1, 0, 0, 0),
    "crate": (0, 0, 1, 0, 0, 0),
    "chest": (0, 0, 1, 1, 0, 0),
    "torch": (0, 0, 3, 1, 0, 1),
    "grass": (0, 0, 1, 0, 0, 0),
    "dirt": (0, 0, 1, 0, 0, 0),
    "water": (0, 0, 1, 0, 0, 0),
    "cobble": (2, 0, 2, 0, 0, 0),
    "scifi_panel": (0, 0, 2, 0, 0, 0),
    "iso_tile": (0, 0, 2, 0, 0, 0),
    "tree": (0, 1, 2, 0, 0, 0),
    "coin": (0, 0, 1, 0, 0, 0),
    "energy_cell": (0, 0, 3, 0, 0, 0),
    "ground_top": (0, 0, 3, 0, 0, 0),
    "ground_fill": (0, 0, 2, 0, 0, 0),
    "wall_back": (0, 0, 2, 0, 0, 0),
    "ledge": (0, 0, 1, 0, 0, 0),
    "pillar": (0, 0, 2, 0, 0, 0),
    "stair_step": (0, 0, 2, 0, 0, 0),
    "window_arch": (0, 0, 2, 0, 0, 0),
    "door": (4, 0, 3, 1, 0, 2),
    # round 2 kinds
    "stair_step_left": (0, 0, 2, 0, 0, 0),
    "ledge_left": (0, 0, 1, 0, 0, 0),
    "ledge_right": (0, 0, 1, 0, 0, 0),
    "chain": (0, 0, 2, 0, 0, 0),
    "tree_small": (0, 0, 2, 0, 0, 0),
    "bush": (0, 1, 1, 0, 0, 0),
    "rock": (0, 0, 1, 0, 0, 0),
    "flower": (0, 0, 3, 0, 0, 0),
    "iso_grass": (0, 0, 1, 0, 0, 0),
    "iso_paving": (3, 0, 1, 0, 0, 0),
    "iso_tree": (0, 1, 2, 0, 0, 0),
    "iso_crate": (0, 0, 1, 0, 0, 0),
    "iso_chest": (0, 0, 1, 2, 0, 0),
    "iso_house": (0, 1, 4, 2, 0, 0),
    "scifi_door": (8, 0, 4, 0, 0, 0),
    "scifi_stair": (2, 0, 3, 0, 0, 0),
    "scifi_stair_left": (2, 0, 3, 0, 0, 0),
    "catwalk": (0, 0, 2, 0, 0, 0),
    "pipe": (4, 0, 2, 0, 0, 0),
    "vent": (4, 0, 2, 0, 0, 1),
    "hazard_stripe": (1, 0, 3, 0, 0, 0),
    "wall_light": (0, 0, 2, 0, 0, 1),
    "scifi_crate": (5, 0, 4, 0, 0, 0),
}
BASELINE_KEYS = ("orphan_pixels", "jaggy_kinks", "ramp_count", "ramp_issues", "near_duplicate_pairs", "rare_colors")


class TileBaselineTests(unittest.TestCase):
    def test_every_tile_kind_has_a_baseline(self) -> None:
        self.assertEqual(set(TILE_BASELINES), set(TILE_KINDS))

    def test_tile_kinds_quality_baselines(self) -> None:
        hero = make_draft_image("humanoid_right", HERO_PAL)
        for kind in TILE_KINDS:
            im, extras, _ = generate_tile_image(kind, None, None, hero if kind == "hud_portrait" else None,
                                                outline="black")
            with self.subTest(kind=kind):
                for frame in [im] + [f for _, f in extras]:
                    res = check_quality(frame)
                    EdgeCaseAndApiTests._assert_shape(self, res)
                    m = res["metrics"]
                    # Generic sanity bounds that every built-in kind must hold.
                    self.assertEqual(m["near_duplicate_pairs"], 0, kind)
                    self.assertGreaterEqual(m["ramp_count"], 1, kind)
                    self.assertLessEqual(m["orphan_ratio"], 0.12, kind)
                    self.assertLessEqual(m["jaggy_kinks"], 4, kind)
                    self.assertLessEqual(m["ramp_issues"], 2, kind)
                    self.assertGreaterEqual(res["score"], 3.0, kind)
                snap = tuple(check_quality(im)["metrics"][k] for k in BASELINE_KEYS)
                self.assertEqual(snap, TILE_BASELINES[kind], kind)

    def test_tiles_are_deterministic(self) -> None:
        for kind in ("brick", "torch", "tree"):
            a, _, _ = generate_tile_image(kind)
            b, _, _ = generate_tile_image(kind)
            self.assertEqual(check_quality(a), check_quality(b))


if __name__ == "__main__":
    unittest.main()
