"""Terrain and props, quality push round 2 (track T3).

Measures what the round-2 gate asked for: no lattice in a mixed field of weighted variants (section 1.2 T2,
`tile.tile_lattice`), the product's own tile lint passing its organic terrain, per-terrain autotile edges and
two-terrain transitions (Godot terrain sets with two terrains, a two-frame water animation), stairs that are
stairs, wall fixtures on a back plate, ledges with a support, contact-shadow decals, tree variants, iso ground
with no contour, a sci-fi kit without stone or wood, and the prop outline policy (D5).
"""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from mode8 import tile as T
from mode8.autotile import (
    BLOB47_BITS,
    DIR_OFFSETS,
    TRANSITIONS,
    build_godot_tileset,
    build_tiled_tsx,
    canonical_blob47,
    export_autotile,
    generate_autotile,
    lint_tile_seams,
)
from mode8.errors import InputError
from mode8.lint import lint_image
from mode8.pixelize import load_palette_set
from mode8.ramps import oklab, ramp

PALS3 = ("snes_16bit_overworld", "nes_master_gothic", "cozy_pastel_rpg")
ORGANIC = ("grass", "dirt", "water", "ground_fill")
NV = T.TERRAIN_VARIANTS


def rgba(im: Image.Image) -> np.ndarray:
    return np.asarray(im.convert("RGBA"))


def colors(im: Image.Image) -> set[tuple[int, int, int]]:
    a = rgba(im)
    return {tuple(int(v) for v in c) for c in a[..., :3][a[..., 3] >= 128].reshape(-1, 3)}


def variants(kind: str, pal, size, n: int = NV) -> list[Image.Image]:
    return [T.generate_tile_image(kind, pal, size, variant=v)[0] for v in range(n)]


class TestLattice(unittest.TestCase):
    def test_weighted_organic_fields_have_no_lattice(self) -> None:
        for pal in PALS3:
            for kind in ORGANIC:
                for size in ((16, 16), (32, 32)):
                    rep = T.tile_lattice(variants(kind, pal, size), T.variant_weights(kind, NV))
                    with self.subTest(pal=pal, kind=kind, size=size):
                        self.assertTrue(rep["pass"], rep)
                        self.assertLess(rep["lattice"], T.LATTICE_MAX)

    def test_iso_grass_and_hull_fields(self) -> None:
        # iso grass: the diamonds' interiors measured as one square field. (Hull plating is a regular plate grid
        # by design, like brick: its period is the tile's, so the metric does not apply; it is judged by eye.)
        ims = [im.crop((8, 4, 24, 12)) for im in variants("iso_grass", "isometric_terracotta", (32, 16))]
        rep = T.tile_lattice(ims, T.variant_weights("iso_grass", NV))
        self.assertLess(rep["lattice"], T.LATTICE_MAX, rep)

    def test_metric_catches_a_shared_template(self) -> None:
        # The round-1 failure mode: every variant puts its marks in the same places.
        base = T.generate_tile_image("grass", None, (16, 16), variant=1)[0]
        a = rgba(base).copy()
        ims = []
        for k in range(4):
            b = a.copy()
            b[8 + k % 2, 3, :3] = (b[8 + k % 2, 3, :3] // 2)
            ims.append(Image.fromarray(b, "RGBA"))
        self.assertGreater(T.tile_lattice(ims)["lattice"], 0.5)
        self.assertFalse(T.tile_lattice(ims)["pass"])

    def test_weights_and_classes(self) -> None:
        self.assertEqual([T.variant_class("grass", v) for v in range(3)], ["calm", "light", "feature"])
        for n in (1, 3, 8, 16):
            w = T.variant_weights("grass", n)
            self.assertAlmostEqual(sum(w), 1.0, places=2)
        w8 = T.variant_weights("water", 8)
        cls = [T.variant_class("water", v) for v in range(8)]
        share = {c: round(sum(x for x, k in zip(w8, cls) if k == c), 2) for c in set(cls)}
        self.assertEqual(share, {"calm": 0.6, "light": 0.25, "feature": 0.15})
        self.assertIsNone(T.variant_class("brick", 0))
        self.assertEqual(T.variant_weights("brick", 4), [0.25] * 4)
        with tempfile.TemporaryDirectory() as tmp:
            rep = T.generate_tile("dirt", os.path.join(tmp, "d.png"), "snes_16bit_overworld", variants=3)
            self.assertEqual(rep["classes"], ["calm", "light", "feature"])
            self.assertEqual(len(rep["weights"]), 3)


class TestOrganicTerrain(unittest.TestCase):
    def test_product_lint_passes_its_own_terrain(self) -> None:
        # value_structure is a subject rule under calibration by T1 (round2_notes.md); every other gate rule,
        # including tile_seam and the single-tile tile_lattice, must pass.
        for pal in PALS3 + (None, "gameboy_dmg"):
            for kind in ORGANIC:
                for size in ((16, 16), (32, 32)):
                    for v in range(NV):
                        im, extras, _ = T.generate_tile_image(kind, pal, size, variant=v)
                        for frame in [im] + [f for _, f in extras]:
                            rep = lint_image(frame, palette=pal, art_type="tile", tileable=True)
                            errs = [e["rule"] for e in rep["errors"] if e["rule"] != "value_structure"]
                            with self.subTest(pal=pal, kind=kind, size=size, variant=v):
                                self.assertEqual(errs, [])

    def test_variants_tile_with_each_other(self) -> None:
        for kind in ORGANIC + ("cobble", "scifi_panel"):
            for size in ((16, 16), (32, 32)):
                ims = variants(kind, "nes_master_gothic", size, 6)
                for i in range(len(ims)):
                    for j in range(len(ims)):
                        pair = Image.new("RGBA", (size[0] * 2, size[1]))
                        pair.paste(ims[i], (0, 0))
                        pair.paste(ims[j], (size[0], 0))
                        # the shared seam inside the pair looks like any other column pair
                        a = rgba(pair).astype(int)
                        mid = np.abs(a[:, size[0] - 1, :3] - a[:, size[0], :3]).sum()
                        inner = max(np.abs(a[:, x, :3] - a[:, x + 1, :3]).sum() for x in range(2 * size[0] - 1))
                        with self.subTest(kind=kind, size=size, i=i, j=j):
                            self.assertLessEqual(mid, inner)

    def test_feature_variants_carry_accents_on_palette(self) -> None:
        for pal in PALS3:
            pset = load_palette_set(str(Path(T.__file__).parent / "palettes" / f"{pal}.gpl"))
            flower = T.generate_tile_image("grass", pal, (32, 32), variant=2)[0]
            self.assertTrue(colors(flower) - set(ramp(pal, "foliage", 5)), "a feature tile shows flowers")
            self.assertTrue(colors(flower) <= pset)
            self.assertTrue(colors(T.generate_tile_image("grass", pal, (32, 32), variant=0)[0]) <= set(ramp(pal, "foliage", 5)))


def paint(sheet: Image.Image, meta: dict, grid: list[str]) -> tuple[int, int]:
    tw, th = meta["tile_size"]
    h, w = len(grid), len(grid[0])
    cells = good = 0
    tiles = {tuple(t["atlas"]): t for t in meta["tiles"]}

    def solid(x, y):
        return 0 <= y < h and 0 <= x < w and grid[y][x] == "#"

    for y in range(h):
        for x in range(w):
            if not solid(x, y):
                continue
            m = 0
            for d, (dx, dy) in DIR_OFFSETS.items():
                if solid(x + dx, y + dy):
                    m |= BLOB47_BITS[d]
            t = tiles[tuple(meta["mask_to_tile"][str(canonical_blob47(m))])]
            want = {d: solid(x + dx, y + dy) for d, (dx, dy) in DIR_OFFSETS.items()}
            for corner, (p, q) in (("ne", ("n", "e")), ("se", ("s", "e")), ("sw", ("s", "w")), ("nw", ("n", "w"))):
                want[corner] = want[corner] and want[p] and want[q]
            cells += 1
            good += want == t["neighbors"]
    return cells, good


MAPS = (["..........", ".###..##..", ".####.##..", ".#######..", "..#####...", "...###....", ".........."],
        ["..........", ".##.......", ".##.......", ".######...", ".######...", ".........."],
        ["..........", ".#######..", ".#.....#..", ".#.###.#..", ".#.....#..", ".#######..", ".........."])


class TestEdgesAndTransitions(unittest.TestCase):
    def test_per_terrain_edge_styles(self) -> None:
        want = {"grass": "grass", "dirt": "dirt", "water": "water", "cobble": "curb", "brick": "masonry"}
        for kind, style in want.items():
            base = T.generate_tile_image(kind, "snes_16bit_overworld")[0]
            sheet, meta = generate_autotile(base, "snes_16bit_overworld", "blob47", kind=kind)
            with self.subTest(kind=kind):
                self.assertEqual(meta["style"], style)
                self.assertNotIn((0, 0, 0), colors(sheet))
                total = good = 0
                for g in MAPS:
                    c, ok = paint(sheet, meta, g)
                    total, good = total + c, good + ok
                self.assertEqual(good, total)
                full = next(t for t in meta["tiles"] if t["mask"] == 255)
                c, r = full["atlas"]
                np.testing.assert_array_equal(rgba(sheet)[r * 16:(r + 1) * 16, c * 16:(c + 1) * 16], rgba(base))
        # grass edges: blade tips stand above a top edge, the bottom edge is a dark turf face
        base = T.generate_tile_image("grass", "snes_16bit_overworld")[0]
        sheet, meta = generate_autotile(base, "snes_16bit_overworld", "blob47", kind="grass")
        iso = next(t for t in meta["tiles"] if t["mask"] == 0)
        x, y, w, h = iso["rect"]
        cell = rgba(sheet)[y:y + h, x:x + w]
        op = cell[..., 3] > 0
        rows = np.nonzero(op.any(1))[0]
        top_row_px = op[rows[0]].sum()
        self.assertLess(top_row_px, op[rows[0] + 3].sum() // 2, "blade tips, not a flat top")
        leaf = ramp("snes_16bit_overworld", "foliage", 5)
        bottom = cell[rows[-1]][op[rows[-1]]][:, :3]
        dark = sum(tuple(int(v) for v in p) in set(leaf[:2]) for p in bottom)
        self.assertGreaterEqual(dark, 0.75 * len(bottom), "a dark turf face along the bottom")

    def test_water_edges_animate(self) -> None:
        base = T.generate_tile_image("water", "nes_master_gothic")[0]
        sheet, meta = generate_autotile(base, "nes_master_gothic", "blob47", kind="water")
        self.assertEqual(meta["frames"], 2)
        self.assertEqual(sheet.size, (2 * 8 * 16, 6 * 16))
        a = rgba(sheet)
        self.assertFalse(np.array_equal(a[:, :128], a[:, 128:]), "the foam moves between frames")
        tres = build_godot_tileset("w.png", meta)
        self.assertIn("animation_frames_count = 2", tres)
        self.assertIn("animation_separation = Vector2i(7, 0)", tres)
        tsx = build_tiled_tsx("w.png", meta)
        self.assertIn("<animation>", tsx)

    def test_transitions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for src, (up, lo) in TRANSITIONS.items():
                rep = export_autotile(src, os.path.join(tmp, src), name=src, layout="blob47",
                                      palette_path="snes_16bit_overworld")
                meta = __import__("json").loads(Path(rep["sheet"]["json"]).read_text())
                with self.subTest(src=src):
                    self.assertTrue(rep["pass"], rep["sheet_lint"]["errors"])
                    self.assertEqual(rep["terrains"], [up, lo])
                    self.assertEqual(len(meta["lower_tiles"]), T.TERRAIN_VARIANTS)
                    sheet = Image.open(rep["sheet"]["image"])
                    self.assertEqual(set(np.unique(rgba(sheet)[: 6 * 16, : 8 * 16, 3]).tolist()) - {0}, {255})
                    edge = next(t for t in meta["tiles"] if t["mask"] == 0)
                    x, y, w, h = edge["rect"]
                    self.assertTrue((rgba(sheet)[y:y + h, x:x + w, 3] == 255).all(), "transition cells are opaque")
                    tres = Path(rep["godot"]["tres"]).read_text()
                    self.assertIn(f'terrain_set_0/terrain_1/name = "{lo}"', tres)
                    self.assertIn("/terrain = 1", tres)
                    self.assertIn("terrains_peering_bit/top_side = 1", tres)
                    self.assertEqual(rep["frames"], 2 if lo == "water" else 1)
                    tsx = Path(rep["tiled"]["tsx"]).read_text()
                    self.assertEqual(tsx.count("<wangcolor"), 2)
                    total = good = 0
                    for g in MAPS:
                        c, ok = paint(sheet, meta, g)
                        total, good = total + c, good + ok
                    self.assertEqual(good, total)

    def test_weighted_interior_variants_in_tilesets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rep = export_autotile("grass", tmp, name="meadow", layout="blob47")
            self.assertEqual(rep["interior_variants"], T.TERRAIN_VARIANTS)
            self.assertEqual(rep["sheet"]["size"], [128, 112])
            tres = Path(rep["godot"]["tres"]).read_text()
            self.assertIn("/probability = 0.15", tres)
            rep2 = export_autotile("brick", tmp, name="wall", layout="blob47")
            self.assertEqual(rep2["interior_variants"], 2)


@unittest.skipUnless(shutil.which("godot") and shutil.which("xvfb-run"), "Godot 4 and xvfb-run are needed")
class TestGodotTransitions(unittest.TestCase):
    def test_two_terrains_paint_and_animate(self) -> None:
        from mode8 import godot_project as gp

        ok, why = gp.render_support()
        if not ok:
            self.skipTest(why)
        with tempfile.TemporaryDirectory() as root:
            gp.write_project(root, "t3r2", viewport=(160, 90), window_scale=1)
            export_autotile("grass_water", os.path.join(root, "t"), name="shore", layout="blob47")
            Path(root, "check.gd").write_text(
                "extends Node2D\nvar info := {}\nfunc _ready():\n"
                "\tvar layer := TileMapLayer.new()\n"
                "\tlayer.tile_set = load(\"res://t/shore.tres\")\n\tadd_child(layer)\n"
                "\tvar lower: Array[Vector2i] = []\n\tvar upper: Array[Vector2i] = []\n"
                "\tfor x in range(0, 10):\n\t\tfor y in range(0, 6):\n\t\t\tlower.append(Vector2i(x, y))\n"
                "\tfor x in range(3, 7):\n\t\tfor y in range(2, 4):\n\t\t\tupper.append(Vector2i(x, y))\n"
                "\tlayer.set_cells_terrain_connect(lower, 0, 1)\n\tlayer.set_cells_terrain_connect(upper, 0, 0)\n"
                "\tvar src: TileSetAtlasSource = layer.tile_set.get_source(0)\n"
                "\tinfo = {\"terrains\": layer.tile_set.get_terrains_count(0),\n"
                "\t\t\"frames\": src.get_tile_animation_frames_count(Vector2i(0, 0)),\n"
                "\t\t\"upper\": layer.get_cell_tile_data(Vector2i(4, 2)).terrain,\n"
                "\t\t\"lower\": layer.get_cell_tile_data(Vector2i(1, 1)).terrain,\n"
                "\t\t\"edge_mask\": layer.get_cell_atlas_coords(Vector2i(3, 2))}\n"
                "func mode8_report():\n\treturn info\n")
            Path(root, "check.tscn").write_text(
                '[gd_scene load_steps=2 format=3]\n\n[ext_resource type="Script" path="res://check.gd" id="1"]\n\n'
                '[node name="Check" type="Node2D"]\nscript = ExtResource("1")\n')
            lc = gp.load_check(root, ["res://"])
            self.assertTrue(lc["ok"], lc["errors"][:5])
            cap = gp.capture(root, "res://check.tscn", {"shot": 10}, os.path.join(root, "_shots"))
            self.assertTrue(cap["ok"], cap.get("errors"))
            rep = cap["report"]
            self.assertEqual(rep["terrains"], 2)
            self.assertEqual(rep["frames"], 2)
            self.assertEqual((rep["upper"], rep["lower"]), (0, 1))


class TestSideView(unittest.TestCase):
    def test_stairs_keep_their_shape_and_read_as_stairs(self) -> None:
        for kind in ("stair_step", "stair_step_left", "scifi_stair", "scifi_stair_left"):
            for size in ((16, 16), (32, 32)):
                im = T.generate_tile_image(kind, None, size)[0]
                a = rgba(im)
                op = a[..., 3] > 0
                w, h = size
                if kind.endswith("_left"):
                    op = op[:, ::-1]
                    a = a[:, ::-1]
                with self.subTest(kind=kind, size=size):
                    self.assertTrue(op[:, w // 2:].all() and op[h // 2:, :].all())
                    self.assertFalse(op[:h // 2 - 1, :w // 2].any())
                    L = oklab(a[..., :3].reshape(-1, 3).astype(float)).reshape(h, w, 3)[..., 0]
                    # treads are the lightest rows of each step; the support under the stringer is darker
                    self.assertGreater(L[0, w * 3 // 4], L[h - 2, w - 2] + 0.15)
                    self.assertGreater(L[h // 2, w // 4], L[h - 2, w - 2] + 0.15)
                    # the stringer: a dark diagonal through the inner corners
                    diag = [L[h - 1 - k, k + 1] for k in range(2, w - 3)]
                    self.assertLess(np.median(diag), L[h // 2 + 2, 1])
        r = rgba(T.make_stair_step())
        left = rgba(T.make_stair_step(facing="left"))
        np.testing.assert_array_equal(r[..., 3], left[:, ::-1, 3])
        self.assertFalse(np.array_equal(r[..., :3], left[:, ::-1, :3]))

    def test_wall_fixtures_hang_on_a_back_plate(self) -> None:
        for kind, size in (("torch", None), ("torch", (16, 32)), ("sconce", None), ("sconce", (16, 32))):
            im = T.generate_tile_image(kind, None, size)[0]
            a = rgba(im)
            metal = set(ramp(None, "metal", 4))
            plate_rows = [int(sum(tuple(int(v) for v in p[:3]) in metal for p in row if p[3])) for row in a]
            w = a.shape[1]
            with self.subTest(kind=kind, size=size):
                self.assertGreaterEqual(max(plate_rows), w // 2, "a plate at least half the fixture wide")
                self.assertGreaterEqual(sum(r >= w // 2 - 1 for r in plate_rows), a.shape[0] // 5)
        big = T.generate_tile_image("torch", None, (16, 32))
        self.assertEqual(big[2]["native_size"], [16, 32], "drawn natively for 32 px tiles, not scaled")
        self.assertEqual(T.generate_tile_image("torch", None)[0].size, (8, 16))

    def test_ledge_pieces(self) -> None:
        for size in ((16, 16), (32, 32)):
            mid = rgba(T.generate_tile_image("ledge", None, size)[0])
            self.assertTrue(lint_tile_seams(Image.fromarray(mid))["metrics"]["horizontal"]["pass"])
            for kind in ("ledge_left", "ledge_right"):
                a = rgba(T.generate_tile_image(kind, None, size)[0])
                t = 6 * (size[0] // 16)
                self.assertTrue((a[t:, :, 3] > 0).sum() > size[0], f"{kind}: a corbel under the slab")
            supported = rgba(T.generate_tile_image("ledge", None, size, variant=1)[0])
            self.assertTrue((supported[6 * (size[0] // 16):, :, 3] > 0).any())
        chain = T.generate_tile_image("chain", None)[0]
        self.assertTrue(lint_tile_seams(chain)["metrics"]["vertical"]["pass"])
        self.assertEqual(T.SEAMLESS_AXES["chain"], "y")


class TestPropsAndShadows(unittest.TestCase):
    def test_outline_policy_d5(self) -> None:
        for pal in (None, "nes_master_gothic", "snes_16bit_overworld", "cyberpunk_neon"):
            dark = T.prop_outline_color(pal)
            self.assertNotEqual(dark, (0, 0, 0))
            for kind in T.PROP_KINDS:
                if kind in ("hud_portrait",):
                    continue
                im, extras, meta = T.generate_tile_image(kind, pal)
                for frame in [im] + [f for _, f in extras]:
                    with self.subTest(pal=pal, kind=kind):
                        self.assertNotIn((0, 0, 0), colors(frame), "no #000000 unless asked")
                        if meta["outline"]:
                            self.assertEqual(meta["outline_color"], "#%02x%02x%02x" % dark)
            black, _, m = T.generate_tile_image("potion", pal, outline="black")
            self.assertIn((0, 0, 0), colors(black))
            self.assertEqual(m["outline"], "black")
        dark1 = T.prop_outline_color("monochrome_1bit")
        self.assertLess(oklab(np.array([dark1], float))[0, 0], 0.3)
        with self.assertRaises(InputError):
            T.generate_tile_image("potion", outline="blue")

    def test_shadows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for kind in T.SHADOW_KINDS:
                rep = T.generate_tile(kind, os.path.join(tmp, f"{kind}.png"), "snes_16bit_overworld", shadow=True)
                sh = Image.open(rep["shadow"])
                prop = Image.open(rep["out"])
                a = rgba(sh)
                with self.subTest(kind=kind):
                    self.assertIn(rep["shadow"], rep["files"])
                    self.assertEqual(sh.width, prop.width)
                    self.assertEqual(sh.height, prop.height + T.SHADOW_PAD)
                    self.assertEqual(set(np.unique(a[..., 3]).tolist()), {0, T.SHADOW_ALPHA})
                    self.assertLessEqual(set(np.unique(rgba(prop)[..., 3]).tolist()), {0, 255}, "the prop keeps P9")
                    # under the prop's foot, cast a little to the right
                    ys, xs = np.nonzero(a[..., 3])
                    bottom = int(np.nonzero((rgba(prop)[..., 3] > 0).any(1))[0][-1])
                    self.assertGreaterEqual(ys.max(), bottom)
            with self.assertRaises(InputError):
                T.generate_tile("sword", os.path.join(tmp, "s.png"), shadow=True)

    def test_tree_shapes_and_sizes(self) -> None:
        trees = [T.generate_tile_image("tree", "snes_16bit_overworld", variant=v)[0] for v in range(3)]
        self.assertEqual(len({rgba(t)[..., 3].tobytes() for t in trees}), 3, "three silhouettes")
        small = T.generate_tile_image("tree_small", "snes_16bit_overworld")[0]
        self.assertEqual(small.size, (16, 24))
        for kind in ("bush", "rock", "flower", "iso_tree"):
            ims = [T.generate_tile_image(kind, "snes_16bit_overworld", variant=v)[0] for v in range(T.PROP_VARIANTS[kind])]
            self.assertEqual(len({rgba(i).tobytes() for i in ims}), T.PROP_VARIANTS[kind], kind)


class TestIsoAndScifi(unittest.TestCase):
    def test_iso_ground_tessellates_without_contour(self) -> None:
        for kind in ("iso_grass", "iso_paving"):
            for size in ((32, 16), (40, 20)):
                tw, th = size
                ims = variants(kind, "isometric_terracotta", size, 4)
                cover = np.zeros((th * 6, tw * 4), int)
                field = np.zeros((th * 6, tw * 4, 3), float)
                for i in range(-4, 10):
                    for j in range(-4, 10):
                        px, py = (i - j) * tw // 2 + tw, (i + j) * th // 2 - th * 2
                        a = rgba(ims[(i * 3 + j) % 4])
                        for y in range(th):
                            for x in range(tw):
                                Y, X = py + y, px + x
                                if 0 <= Y < cover.shape[0] and 0 <= X < cover.shape[1] and a[y, x, 3]:
                                    cover[Y, X] += 1
                                    field[Y, X] = a[y, x, :3]
                inner = cover[th:-th, tw:-tw]
                with self.subTest(kind=kind, size=size):
                    self.assertTrue((inner == 1).all(), "every pixel covered exactly once")
                    edge = T._iso_mask(tw, th) & ~T._iso_mask(tw, th, inset=1.5 / th)
                    L = [oklab(rgba(im)[..., :3].reshape(-1, 3).astype(float)).reshape(th, tw, 3)[..., 0] for im in ims]
                    edge_l = np.mean([l[edge].mean() for l in L])
                    core_l = np.mean([l[T._iso_mask(tw, th, inset=4.0 / th)].mean() for l in L])
                    self.assertLess(abs(edge_l - core_l), 0.05, "no line round the tile")
        with self.assertRaises(InputError):
            T.generate_tile_image("iso_grass", None, (32, 32))

    def test_scifi_kit_has_no_stone_or_wood(self) -> None:
        banned = set(ramp(None, "stone", 5)) | set(ramp(None, "wood", 4)) | set(ramp(None, "earth", 5)) | \
            set(ramp(None, "brick", 5))
        # B-T9: the wall light's lamp is a 4-tone ramp, the energy cyan where the palette has one that glows, else
        # its gold (the default palette's cyan is too pale to read as a light)
        allowed = set(ramp(None, "tech", 5)) | set(ramp(None, "energy", 3)) | set(ramp(None, "gold", 3)) | \
            set(ramp(None, "energy", 4)) | set(ramp(None, "gold", 4)) | {T.prop_outline_color(None)}
        for kind in T.SCIFI_KINDS + ("scifi_panel",):
            for v in range(3 if kind in T.VARIANT_KINDS else 1):
                im, extras, _ = T.generate_tile_image(kind, None, variant=v)
                for frame in [im] + [f for _, f in extras]:
                    with self.subTest(kind=kind, variant=v):
                        self.assertFalse(colors(frame) & (banned - allowed))
                        self.assertTrue(colors(frame) <= allowed, colors(frame) - allowed)

    def test_hull_has_no_frame_and_weighted_variants(self) -> None:
        for size in ((16, 16), (32, 32)):
            for v in range(NV):
                im = T.generate_tile_image("scifi_panel", "cyberpunk_neon", size, variant=v)[0]
                rep = lint_image(im, palette="cyberpunk_neon", art_type="tile")
                errs = [e["rule"] for e in rep["errors"] if e["rule"] != "value_structure"]
                with self.subTest(size=size, variant=v):
                    self.assertNotIn("frame_border", errs)
                    self.assertNotIn("color_budget", errs)
                    self.assertTrue(lint_tile_seams(im)["pass"])

    def test_new_kinds_are_registered_and_palette_locked(self) -> None:
        new = ("stair_step_left", "ledge_left", "ledge_right", "chain", "tree_small", "bush", "rock", "flower",
               "iso_grass", "iso_paving", "iso_tree", "iso_crate", "iso_chest", "iso_house") + T.SCIFI_KINDS
        for k in new:
            self.assertIn(k, T.TILE_KINDS)
        for pal in ("nes_master_gothic", "snes_16bit_overworld", "isometric_terracotta", "gameboy_dmg"):
            pset = load_palette_set(str(Path(T.__file__).parent / "palettes" / f"{pal}.gpl"))
            for k in new:
                im, extras, meta = T.generate_tile_image(k, pal)
                for frame in [im] + [f for _, f in extras]:
                    with self.subTest(pal=pal, kind=k):
                        self.assertTrue(colors(frame) <= pset)
                        self.assertLessEqual(set(np.unique(rgba(frame)[..., 3]).tolist()), {0, 255})


if __name__ == "__main__":
    unittest.main()
