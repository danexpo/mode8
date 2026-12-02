"""Terrain, side-view pieces, props, palette ramps and autotiles (quality push round 1, track T3).

Checks the measured parts of plan sections 1.1 and 1.2: palette lock, named ramps (P5 value steps,
P6 hue shift, one ramp per material), seamless and mutually seamless variants, clusters instead of
single-pixel confetti (P2/T4), side-view pieces that stack, props with one outline policy, autotile
edges with a dark contour, and Godot TileSets with physics that load from any res:// depth.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from mode8.autotile import (
    DIR_OFFSETS,
    BLOB47_BITS,
    build_godot_tileset,
    canonical_blob47,
    export_autotile,
    generate_autotile,
    lint_tile_seams,
)
from mode8.errors import AssetExistsError, InputError
from mode8.lint import GATE_FLAT_ORPHAN_RATIO, GATE_PROFILES
from mode8.pixelize import load_palette_set
from mode8.quality import orphan_stats
from mode8.ramps import (
    MATERIALS,
    canonical_material,
    declared_ramps,
    derive_ramps,
    palette_ramps,
    ramp,
    ramp_stats,
)
from mode8.tile import (
    PROP_KINDS,
    SEAMLESS_AXES,
    SIDE_KINDS,
    TERRAIN_KINDS,
    TERRAIN_VARIANTS,
    TILE_KINDS,
    generate_tile,
    generate_tile_image,
    prop_outline_color,
    variant_weights,
)

REPO = Path(__file__).resolve().parent.parent
PALETTES = sorted((REPO / "mode8" / "palettes").glob("*.gpl"))
# Palettes with enough colors for full ramps (P5/P6 are graded on these; the 2-16 color palettes
# cannot hold 3+ tones per material and are only checked for ramp coherence).
RAMP_GRADE = ("nes_master_gothic", "snes_16bit_overworld", "cutscene_painterly_48", "isometric_terracotta",
              "cyberpunk_neon", "cozy_pastel_rpg")
MATERIAL_OF = {"grass": "foliage", "dirt": "earth", "water": "water", "cobble": "stone", "brick": "brick",
               "ground_fill": "earth", "wall_back": "stone", "ledge": "stone", "pillar": "stone"}
BLACK = (0, 0, 0)
# Transparent props with a contour. Round 2: the iso ground and the sci-fi kit's tiles are synthesized tiles,
# not props (no contour by design), and `scifi_crate` is an opaque crate drawn without one, like `crate`.
PROPS = tuple(k for k in PROP_KINDS if k not in ("hud_portrait", "gate", "crate", "scifi_crate"))


def rgba(im: Image.Image) -> np.ndarray:
    return np.asarray(im.convert("RGBA"))


def colors(im: Image.Image) -> set[tuple[int, int, int]]:
    a = rgba(im)
    return {tuple(int(v) for v in c) for c in a[..., :3][a[..., 3] >= 128].reshape(-1, 3)}


def orphan_ratio(im: Image.Image, wrap: bool, outline: tuple[int, int, int] = BLACK) -> float:
    """Share of opaque non-outline pixels with no 8-neighbour of the same color (P2)."""
    a = rgba(im).astype(np.int64)
    key = (a[..., 0] << 16) | (a[..., 1] << 8) | a[..., 2]
    op = a[..., 3] >= 128
    key = np.where(op, key, -1)
    h, w = key.shape
    if wrap:
        nbs = [np.roll(np.roll(key, dy, 0), dx, 1) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dx or dy]
    else:
        p = np.pad(key, 1, constant_values=-2)
        nbs = [p[1 + dy:1 + dy + h, 1 + dx:1 + dx + w] for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dx or dy]
    same = np.zeros_like(op)
    for n in nbs:
        same |= n == key
    lonely = op & ~same & (key != ((outline[0] << 16) | (outline[1] << 8) | outline[2]))
    return float(lonely.sum()) / max(1, int(op.sum()))


class TestRamps(unittest.TestCase):
    def test_every_bundled_palette_declares_ramps_that_parse(self) -> None:
        self.assertEqual(len(PALETTES), 17)
        for p in PALETTES:
            decl = declared_ramps(str(p))
            self.assertTrue(decl, p.name)
            pal = load_palette_set(str(p))
            for name, cols in decl.items():
                self.assertTrue(name == "*" or canonical_material(name), f"{p.name}: unknown ramp {name}")
                self.assertTrue(set(cols) <= pal, f"{p.name}:{name}")
                self.assertNotIn(BLACK, cols)

    def test_ramp_by_name_alias_and_default(self) -> None:
        self.assertEqual(canonical_material("grass"), "foliage")
        self.assertEqual(canonical_material("steel"), "metal")
        self.assertIsNone(canonical_material("plutonium"))
        self.assertEqual(ramp(None, "stone"), list(MATERIALS["stone"]["default"]))
        self.assertEqual(len(ramp(None, "skin", 3)), 3)
        gothic = ramp("nes_master_gothic", "wood")
        self.assertEqual(gothic, ramp("nes_master_gothic", "timber"))
        with self.assertRaises(InputError):
            ramp(None, "plutonium")
        # Wildcard: a 4-shade handheld palette maps every material onto its one ramp.
        gb = ramp("gameboy_dmg", "brick", 4)
        self.assertEqual(gb, [(15, 56, 15), (48, 98, 48), (139, 172, 15), (155, 188, 15)])

    def test_bundled_ramps_meet_p5_and_p6(self) -> None:
        for stem in RAMP_GRADE:
            for name, cols in declared_ramps(stem).items():
                canon = canonical_material(name)
                st = ramp_stats(cols)
                with self.subTest(palette=stem, ramp=name):
                    for step in st["steps"]:
                        self.assertGreaterEqual(step, 0.045)  # P5 (0.06) with rounding slack for shared tones
                        self.assertLessEqual(step, 0.25)
                    if not MATERIALS[canon].get("emissive"):
                        self.assertLess(st["hue_spread"], 40.0)

    def test_default_ramps_meet_p5_p6(self) -> None:
        for name, spec in MATERIALS.items():
            st = ramp_stats(spec["default"])
            with self.subTest(material=name):
                for step in st["steps"]:
                    self.assertTrue(0.045 <= step <= 0.25, st)
                if not spec.get("emissive"):
                    self.assertLess(st["hue_spread"], 40.0)
                if name not in ("neutral", "shadow"):
                    self.assertGreaterEqual(st["hue_travel"], 8.0)  # P6
                    self.assertTrue(st["warm_lights"], st)

    def test_master_gothic_has_the_core_material_ramps(self) -> None:
        decl = declared_ramps("nes_master_gothic")
        for m in ("stone", "wood", "metal", "flame", "cloth", "brick", "foliage", "skin"):
            self.assertIn(m, decl)
            self.assertGreaterEqual(len(decl[m]), 4 if m != "skin" else 3, m)
        # No red-and-cyan bricks: the brick ramp stays in one warm hue family.
        self.assertLess(ramp_stats(decl["brick"])["hue_spread"], 40.0)

    def test_auto_derivation_for_undeclared_palettes(self) -> None:
        cols = [(20, 60, 30), (40, 110, 50), (90, 170, 70), (170, 210, 110),
                (60, 30, 30), (130, 60, 40), (200, 120, 70), (60, 60, 70), (140, 140, 150)]
        fol = ramp(cols, "foliage", 3)
        self.assertTrue(all(c in cols[:4] for c in fol), fol)
        self.assertEqual(fol, sorted(fol, key=lambda c: sum(c)))
        groups = derive_ramps(cols)
        self.assertIn("neutral", groups)
        self.assertTrue(palette_ramps(cols))


class TestTerrain(unittest.TestCase):
    def test_palette_lock_and_material_coherence_on_every_palette(self) -> None:
        for p in PALETTES:
            pal = load_palette_set(str(p))
            for kind in TERRAIN_KINDS + SIDE_KINDS:
                im, extras, meta = generate_tile_image(kind, str(p))
                for frame in [im] + [f for _, f in extras]:
                    used = colors(frame)
                    with self.subTest(palette=p.stem, kind=kind):
                        self.assertTrue(used - {BLACK} <= pal)
                        self.assertNotIn(BLACK, used)
                        alpha = set(np.unique(rgba(frame)[..., 3]).tolist())
                        self.assertLessEqual(alpha, {0, 255})
                        if kind in MATERIAL_OF:  # one material, one ramp (T3-1)
                            self.assertTrue(used <= set(ramp(str(p), MATERIAL_OF[kind], 5)), kind)

    def test_seamless_on_declared_axes(self) -> None:
        for pal in (None, "nes_master_gothic", "snes_16bit_overworld", "cozy_pastel_rpg"):
            for kind in TERRAIN_KINDS + ("ground_fill", "wall_back"):
                for size in ((16, 16), (32, 32)):
                    for v in range(3):
                        im = generate_tile_image(kind, pal, size, variant=v)[0]
                        rep = lint_tile_seams(im)
                        with self.subTest(pal=pal, kind=kind, size=size, variant=v):
                            self.assertTrue(rep["pass"], rep["errors"])
                            self.assertEqual(set(np.unique(rgba(im)[..., 3]).tolist()), {255})
            for kind in ("ground_top", "ledge"):
                im = generate_tile_image(kind, pal)[0]
                self.assertTrue(lint_tile_seams(im)["metrics"]["horizontal"]["pass"], kind)
            im = generate_tile_image("pillar", pal)[0]
            self.assertTrue(lint_tile_seams(im)["metrics"]["vertical"]["pass"])

    def test_clusters_not_confetti(self) -> None:
        for pal in (None, "nes_master_gothic", "snes_16bit_overworld", "isometric_terracotta"):
            for kind in TERRAIN_KINDS + SIDE_KINDS:
                for size in ((16, 16), (32, 32)) if kind in TERRAIN_KINDS else ((16, 16),):
                    im = generate_tile_image(kind, pal, size)[0]
                    wrap = SEAMLESS_AXES.get(kind) == "xy"
                    with self.subTest(pal=pal, kind=kind, size=size):
                        self.assertLessEqual(orphan_ratio(im, wrap), 0.01)

    def test_variants_are_distinct_and_mutually_seamless(self) -> None:
        for kind in TERRAIN_KINDS + ("ground_fill", "ground_top", "wall_back"):
            for size in ((16, 16), (32, 32)):
                ims = [rgba(generate_tile_image(kind, None, size, variant=v)[0]) for v in range(4)]
                edge = np.zeros(ims[0].shape[:2], bool)
                if "y" in SEAMLESS_AXES[kind]:
                    edge[[0, -1], :] = True
                edge[:, [0, -1]] = True
                with self.subTest(kind=kind, size=size):
                    for other in ims[1:]:
                        # Shared border ring: any variant can sit next to any other without a seam.
                        np.testing.assert_array_equal(other[edge], ims[0][edge])
                    if kind not in ("cobble", "brick") or size == (16, 16):
                        self.assertGreaterEqual(len({a.tobytes() for a in ims}), 3, "at least 3 distinct variants")

    def test_32px_terrain_is_synthesized_not_upscaled(self) -> None:
        for kind in TERRAIN_KINDS:
            big, _, meta = generate_tile_image(kind, None, (32, 32))
            self.assertEqual(big.size, (32, 32))
            self.assertEqual(meta["native_size"], [32, 32])
            small = big.resize((16, 16), Image.NEAREST).resize((32, 32), Image.NEAREST)
            self.assertNotEqual(small.tobytes(), big.tobytes(), kind)

    def test_water_animates_and_frames_tile(self) -> None:
        im, extras, meta = generate_tile_image("water", "nes_master_gothic")
        self.assertEqual(meta["frames"], 2)
        self.assertNotEqual(im.tobytes(), extras[0][1].tobytes())
        self.assertTrue(lint_tile_seams(extras[0][1])["pass"])

    def test_variant_validation_and_files(self) -> None:
        with self.assertRaises(InputError):
            generate_tile_image("grass", variant=-1)
        with self.assertRaises(InputError):
            generate_tile_image("grass", size=(4, 4))
        with tempfile.TemporaryDirectory() as tmp:
            res = generate_tile("water", os.path.join(tmp, "w.png"), variants=3, variant=5)
            names = sorted(os.path.basename(f) for f in res["files"])
            self.assertEqual(names, ["w.png", "w_2.png", "w_v1.png", "w_v1_2.png", "w_v2.png", "w_v2_2.png"])
            self.assertEqual(res["variant"], 5)
            self.assertEqual(res["seamless"], "xy")
            with self.assertRaises(InputError):
                generate_tile("sword", os.path.join(tmp, "s.png"), variants=2)


class TestSideView(unittest.TestCase):
    def test_ground_top_continues_into_ground_fill(self) -> None:
        for v in range(3):
            top = rgba(generate_tile_image("ground_top", None, variant=v)[0])
            fill = rgba(generate_tile_image("ground_fill", None, variant=v)[0])
            # Below the lip (rows 10+) the top tile is the fill tile, so the fill stacks underneath.
            np.testing.assert_array_equal(top[10:], fill[10:])
            self.assertEqual(set(np.unique(top[:2, :, 3]).tolist()), {0, 255})  # blade tips above the lip
            self.assertTrue((top[2:, :, 3] == 255).all())

    def test_stair_step_stacks_into_even_steps(self) -> None:
        a = rgba(generate_tile_image("stair_step")[0])[..., 3] > 0
        self.assertTrue(a[:, 8:].all() and a[8:, :].all())
        self.assertFalse(a[:7, :8].any())
        # Two units on the diagonal: tread heights go 8 px up every 8 px.
        canvas = np.zeros((32, 32), bool)
        canvas[16:, :16] = a
        canvas[:16, 16:] = a
        tops = [int(np.argmax(canvas[:, x])) for x in range(0, 32, 8)]
        self.assertEqual(tops, [24, 16, 8, 0])

    def test_left_facing_stair_is_a_relit_mirror(self) -> None:
        from mode8.tile import make_stair_step

        right = rgba(make_stair_step())
        left = rgba(make_stair_step(facing="left"))
        np.testing.assert_array_equal(right[..., 3], left[:, ::-1, 3])
        self.assertFalse(np.array_equal(right[..., :3], left[:, ::-1, :3]))  # risers re-lit, not just flipped
        with self.assertRaises(InputError):
            make_stair_step(facing="up")

    def test_wall_back_is_dark_and_low_contrast(self) -> None:
        for pal in (None, "nes_master_gothic"):
            wall = colors(generate_tile_image("wall_back", pal)[0])
            stone = ramp(pal, "stone", 5)
            self.assertTrue(wall <= set(stone[:3]), wall)

    def test_door_is_two_tiles_tall(self) -> None:
        im, _, meta = generate_tile_image("door", "nes_master_gothic")
        self.assertEqual(im.size, (16, 32))
        self.assertEqual(meta["view"], "side")


class TestProps(unittest.TestCase):
    def test_props_one_outline_policy_and_values(self) -> None:
        # One outline policy (P8, D5/BC21): the 1px contour is the palette's darkest non-black color by default,
        # #000000 only with outline="black"; both are the same drawing with the contour recolored.
        for pal in (None, "nes_master_gothic", "snes_16bit_overworld", "cyberpunk_neon"):
            dark = prop_outline_color(pal)
            self.assertNotEqual(dark, BLACK)
            for kind in PROPS:
                im, extras, meta = generate_tile_image(kind, pal)
                blk, blk_extras, blk_meta = generate_tile_image(kind, pal, outline="black")
                self.assertEqual((meta["outline"], meta["outline_color"]), ("dark", "#%02x%02x%02x" % dark), kind)
                self.assertEqual((blk_meta["outline"], blk_meta["outline_color"]), ("black", "#000000"), kind)
                for frame, frame_blk in zip([im] + [f for _, f in extras], [blk] + [f for _, f in blk_extras]):
                    a, b = rgba(frame), rgba(frame_blk)
                    op = a[..., 3] >= 128
                    # Every silhouette pixel touching transparency or the canvas border (4-neighbour) is the
                    # outline (P8). (a platform spans the full width so it can be laid in a row: its sides are open)
                    pad = np.pad(op, 1, constant_values=False)
                    if kind == "platform":
                        pad[:, 0] = pad[:, -1] = True
                    edge = op & ~(pad[:-2, 1:-1] & pad[2:, 1:-1] & pad[1:-1, :-2] & pad[1:-1, 2:])
                    with self.subTest(pal=pal, kind=kind, check="P9 binary alpha"):
                        self.assertEqual(set(np.unique(a[..., 3]).tolist()), {0, 255})
                        np.testing.assert_array_equal(a[..., 3], b[..., 3])
                    with self.subTest(pal=pal, kind=kind, check="P8 contour"):
                        off = sorted({tuple(int(v) for v in c) for c in a[edge][:, :3]} - {dark})
                        self.assertEqual(off, [], "silhouette pixels that are not the contour color")
                        self.assertTrue((b[edge][:, :3] == 0).all(), "outline='black' contour")
                        recolored = (a != b).any(-1)
                        self.assertTrue((a[recolored][:, :3] == dark).all() and (b[recolored][:, :3] == 0).all())
                    with self.subTest(pal=pal, kind=kind, check="P5 3+ values"):
                        self.assertGreaterEqual(len(colors(frame) - {dark}), 3)
                    with self.subTest(pal=pal, kind=kind, check="P2 no orphans"):
                        # Lead decision: T1's calibrated isolated-pixel limits are accepted: sprites 10%,
                        # flat-region specks <= 0.5% (mode8.lint GATE_PROFILES["sprite"] and
                        # GATE_FLAT_ORPHAN_RATIO), measured as lint measures them (quality.orphan_stats on the
                        # #000000-contour drawing, whose contour it ignores).
                        stats = orphan_stats(frame_blk)
                        self.assertLessEqual(orphan_ratio(frame, wrap=False, outline=dark), 0.10)
                        self.assertLessEqual(stats["ratio"], GATE_PROFILES["sprite"]["orphan_ratio"])
                        self.assertLessEqual(stats["flat_ratio"], GATE_FLAT_ORPHAN_RATIO)

    def test_wall_fixtures_have_a_bracket(self) -> None:
        for kind in ("torch", "sconce"):
            im = generate_tile_image(kind)[0]
            metal = set(ramp(None, "metal", 4))
            bottom = colors(im.crop((0, im.height // 2, im.width, im.height)))
            self.assertGreaterEqual(len(bottom & metal), 3, kind)


def paint(sheet: Image.Image, meta: dict, grid: list[str]) -> tuple[Image.Image, int, int]:
    """Paint a map with the blob47 sheet like an engine would; returns (image, cells, matches)."""
    tw, th = meta["tile_size"]
    h, w = len(grid), len(grid[0])
    out = Image.new("RGBA", (w * tw, h * th))
    cells = matches = 0
    tiles = {tuple(t["atlas"]): t for t in meta["tiles"]}

    def solid(x: int, y: int) -> bool:
        return 0 <= y < h and 0 <= x < w and grid[y][x] == "#"

    for y in range(h):
        for x in range(w):
            if not solid(x, y):
                continue
            m = 0
            for d, (dx, dy) in DIR_OFFSETS.items():
                if solid(x + dx, y + dy):
                    m |= BLOB47_BITS[d]
            atlas = tuple(meta["mask_to_tile"][str(canonical_blob47(m))])
            t = tiles[atlas]
            cells += 1
            want = {d: solid(x + dx, y + dy) for d, (dx, dy) in DIR_OFFSETS.items()}
            for corner, (p, q) in (("ne", ("n", "e")), ("se", ("s", "e")), ("sw", ("s", "w")), ("nw", ("n", "w"))):
                want[corner] = want[corner] and want[p] and want[q]
            matches += want == t["neighbors"]
            c, r = atlas
            out.alpha_composite(sheet.crop((c * tw, r * th, c * tw + tw, r * th + th)), (x * tw, y * th))
    return out, cells, matches


MAPS = {
    "blob": ["..............", "....####......", "..########....", "..#########...", "...########...",
             "...###..###...", "....##..###...", ".....#######..", "......####....", ".............."],
    "L": ["............", ".##.........", ".##.........", ".##.........", ".########...", ".########...", "............"],
    "ring": ["............", ".#########..", ".#.......#..", ".#.#####.#..", ".#.#...#.#..", ".#.#####.#..",
             ".#.......#..", ".#########..", "............"],
}


class TestAutotile(unittest.TestCase):
    def test_edges_use_the_terrain_contour_not_black(self) -> None:
        # Round 2 (T3-2): each terrain picks its own edge art with style="auto" (grass overhang, crumbling
        # dirt, water foam, cobble curb stones); masonry keeps the masonry edge.
        edge_style = {"grass": "grass", "brick": "masonry", "cobble": "curb", "dirt": "dirt", "water": "water"}
        for kind in ("grass", "brick", "cobble", "dirt", "water"):
            base = generate_tile_image(kind, "nes_master_gothic")[0]
            sheet, meta = generate_autotile(base, "nes_master_gothic", layout="blob47", kind=kind)
            used = colors(sheet)
            with self.subTest(kind=kind):
                self.assertNotIn(BLACK, used)
                self.assertTrue(used <= load_palette_set(str(REPO / "mode8/palettes/nes_master_gothic.gpl")))
                self.assertEqual(meta["style"], edge_style[kind])
                self.assertEqual(meta["palette"], "nes_master_gothic")
                full = next(t for t in meta["tiles"] if t["mask"] == 255)
                c, r = full["atlas"]
                np.testing.assert_array_equal(rgba(sheet)[r * 16:(r + 1) * 16, c * 16:(c + 1) * 16], rgba(base))
        base = generate_tile_image("brick")[0]
        sheet, _ = generate_autotile(base, None, layout="blob16", kind="brick", outline_color="black")
        self.assertTrue((rgba(sheet)[0, :16, :3] == 0).all() or (rgba(sheet)[0, 1:15, :3] == 0).all())

    def test_outer_corners_round_and_inner_corners_notch(self) -> None:
        base = generate_tile_image("brick")[0]
        sheet, meta = generate_autotile(base, None, layout="blob47", kind="brick")
        a = rgba(sheet)
        iso = next(t for t in meta["tiles"] if t["mask"] == 0)
        x, y, w, h = iso["rect"]
        cell = a[y:y + h, x:x + w]
        self.assertEqual(cell[0, 0, 3], 0)  # rounded outer corner
        self.assertEqual(cell[1, 1, 3], 255)
        notch = next(t for t in meta["tiles"] if t["mask"] == 255 & ~2)
        x, y, w, h = notch["rect"]
        diff = (a[y:y + h, x:x + w] != rgba(base)).any(-1)
        self.assertTrue(diff[:3, 13:].any())
        self.assertFalse(diff[4:, :].any() or diff[:, :12].any())

    def test_painted_maps_match_every_cell(self) -> None:
        total = good = 0
        for kind, view in (("grass", "top"), ("brick", "top"), ("ground_fill", "side")):
            base = generate_tile_image(kind)[0]
            sheet, meta = generate_autotile(base, None, layout="blob47", kind=kind, view=view)
            for grid in MAPS.values():
                _, cells, matches = paint(sheet, meta, grid)
                total += cells
                good += matches
        self.assertEqual(good, total)
        self.assertGreater(total, 250)

    def test_side_view_lip_and_collision(self) -> None:
        base = generate_tile_image("ground_fill", "snes_16bit_overworld")[0]
        sheet, meta = generate_autotile(base, "snes_16bit_overworld", layout="blob16", kind="ground_fill", view="side")
        leaf = set(ramp("snes_16bit_overworld", "foliage", 5))
        top_open = next(t for t in meta["tiles"] if t["mask"] == 2 | 4 | 8)  # E, S, W present, N open
        x, y, w, h = top_open["rect"]
        cell = sheet.crop((x, y, x + w, y + h))
        self.assertTrue(colors(cell.crop((0, 2, 16, 6))) & leaf)
        self.assertEqual(top_open["collision"][0], [0, 2])
        closed = next(t for t in meta["tiles"] if t["mask"] == 15)
        self.assertEqual(closed["collision"][0], [0, 0])

    def test_godot_tileset_physics_relative_paths_and_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rep = export_autotile("grass", tmp, name="meadow", layout="blob47", occluders=True)
            text = Path(rep["godot"]["tres"]).read_text()
            self.assertIn('path="meadow_autotile.png"', text)
            self.assertIn("physics_layer_0/collision_layer = 1", text)
            # Round 2 (T3-1): grass ships TERRAIN_VARIANTS weighted interior variants (47 + 7 extra cells).
            nv = TERRAIN_VARIANTS
            self.assertEqual(text.count("/physics_layer_0/polygon_0/points"), 47 + nv - 1)
            self.assertIn("occlusion_layer_0/light_mask = 1", text)
            self.assertIn('[sub_resource type="CanvasTexture" id="CanvasTexture_atlas"]', text)
            # every interior variant carries its weight (calm / light / feature, about 60/25/15) as probability
            probs = sorted(float(line.rsplit("=", 1)[1]) for line in text.splitlines() if "/probability = " in line)
            self.assertEqual(probs, sorted(variant_weights("grass", nv)))
            self.assertAlmostEqual(sum(probs), 1.0, places=6)
            self.assertEqual(rep["interior_variants"], nv)
            self.assertEqual(rep["sheet"]["size"], [128, 112])
            manifest = Path(rep["sheet"]["json"]).read_text()
            self.assertNotIn(tmp, manifest)
            rep2 = export_autotile("grass", tmp, name="abs", palette_path=str(PALETTES[0]),
                                   godot_res_prefix="res://levels")
            self.assertEqual(rep2["godot"]["atlas_res_path"], "res://levels/abs_autotile.png")
            self.assertEqual(rep2["palette"], PALETTES[0].stem)
            other = Path(tmp) / "scene.tres"
            other.write_text('[gd_resource type="SpriteFrames" format=3]\n')
            with self.assertRaises(AssetExistsError):
                export_autotile("brick", tmp, name="scene")
            self.assertTrue(other.read_text().startswith('[gd_resource type="SpriteFrames"'))
            export_autotile("brick", tmp, name="meadow")  # overwriting our own TileSet is fine
        no_phys = build_godot_tileset("a.png", generate_autotile(generate_tile_image("brick")[0])[1], physics=False)
        self.assertNotIn("physics_layer", no_phys)


@unittest.skipUnless(shutil.which("godot") and shutil.which("xvfb-run"), "Godot 4 and xvfb-run are needed")
class TestGodotLoad(unittest.TestCase):
    def test_terrain_loads_at_three_depths_and_a_body_lands_on_it(self) -> None:
        from mode8 import godot_project as gp

        ok, why = gp.render_support()
        if not ok:
            self.skipTest(why)
        with tempfile.TemporaryDirectory() as root:
            gp.write_project(root, "t3check", viewport=(320, 180), window_scale=1)
            for d in ("terrain", "assets/levels/terrain", "a/b/c/d/terrain"):
                export_autotile("ground_top", os.path.join(root, d), name="ground", layout="blob47", occluders=True)
            Path(root, "check.gd").write_text(
                "extends Node2D\n"
                "var body: CharacterBody2D\n"
                "func _ready():\n"
                "\tvar layer := TileMapLayer.new()\n"
                "\tlayer.tile_set = load(\"res://a/b/c/d/terrain/ground.tres\")\n"
                "\tadd_child(layer)\n"
                "\tvar cells: Array[Vector2i] = []\n"
                "\tfor x in range(0, 20):\n"
                "\t\tfor y in range(7, 11):\n"
                "\t\t\tcells.append(Vector2i(x, y))\n"
                "\tlayer.set_cells_terrain_connect(cells, 0, 0)\n"
                "\tbody = CharacterBody2D.new()\n"
                "\tvar cs := CollisionShape2D.new()\n"
                "\tvar sh := RectangleShape2D.new()\n"
                "\tsh.size = Vector2(10, 14)\n"
                "\tcs.shape = sh\n"
                "\tbody.add_child(cs)\n"
                "\tbody.position = Vector2(40, 20)\n"
                "\tadd_child(body)\n"
                "func _physics_process(delta):\n"
                "\tbody.velocity.y += 600 * delta\n"
                "\tbody.move_and_slide()\n"
                "func mode8_report():\n"
                "\treturn {\"on_floor\": body.is_on_floor(), \"y\": body.position.y}\n")
            Path(root, "check.tscn").write_text(
                '[gd_scene load_steps=2 format=3]\n\n[ext_resource type="Script" path="res://check.gd" id="1"]\n\n'
                '[node name="Check" type="Node2D"]\nscript = ExtResource("1")\n')
            lc = gp.load_check(root, ["res://"])
            self.assertTrue(lc["ok"], lc["errors"][:5])
            cap = gp.capture(root, "res://check.tscn", {"shot": 90}, os.path.join(root, "_shots"))
            self.assertTrue(cap["ok"], cap.get("errors"))
            self.assertTrue(cap["report"]["on_floor"])
            # Standing on the grass lip: tile row 7 starts at y=112, the lip 2 px lower, body half-height 7.
            self.assertAlmostEqual(cap["report"]["y"], 112 + 2 - 7, delta=1.5)


if __name__ == "__main__":
    unittest.main()
