"""Offline tests for the Aseprite reader/writer and the blob autotile generator + engine exports."""
from __future__ import annotations

import json
import struct
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
from PIL import Image

from mode8.aseprite import export_aseprite_to_pngs, read_aseprite, write_aseprite
from mode8.autotile import (
    blob47_masks,
    build_godot_tileset,
    build_tiled_tsx,
    canonical_blob47,
    export_autotile,
    generate_autotile,
    lint_tile_seams,
)
from mode8.lint import lint_image
from mode8.pixelize import load_palette_set
from mode8.tile import make_brick

REPO_ROOT = Path(__file__).resolve().parent.parent
BRICK_PAL = str(REPO_ROOT / "mode8" / "palettes" / "nes_cobalt_brick.gpl")  # BC12: artkit/ is gone


def _random_sprite(rng: np.random.Generator, w: int = 10, h: int = 12, colors=None) -> Image.Image:
    """Binary-alpha RGBA sprite with fully transparent pixels zeroed (canonical form)."""
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    opaque = rng.random((h, w)) < 0.6
    if colors is None:
        arr[..., :3] = rng.integers(0, 256, (h, w, 3), dtype=np.uint8)
    else:
        idx = rng.integers(0, len(colors), (h, w))
        arr[..., :3] = np.array(colors, dtype=np.uint8)[idx]
    arr[..., 3] = np.where(opaque, 255, 0)
    arr[~opaque] = 0
    return Image.fromarray(arr)


def _same(a: Image.Image, b: Image.Image) -> bool:
    return a.size == b.size and a.convert("RGBA").tobytes() == b.convert("RGBA").tobytes()


class AsepriteRoundTripTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.rng = np.random.default_rng(1234)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_header_and_frame_magic(self) -> None:
        path = self.dir / "one.aseprite"
        rep = write_aseprite(str(path), {"idle": _random_sprite(self.rng)})
        data = path.read_bytes()
        size, magic, n_frames, w, h, depth = struct.unpack_from("<IHHHHH", data, 0)
        self.assertEqual(magic, 0xA5E0)
        self.assertEqual(size, len(data))
        self.assertEqual(rep["bytes"], len(data))
        self.assertEqual((n_frames, w, h, depth), (1, 10, 12, 32))
        _, fmagic = struct.unpack_from("<IH", data, 128)
        self.assertEqual(fmagic, 0xF1FA)

    def test_single_layer_exact_round_trip(self) -> None:
        im = _random_sprite(self.rng, 17, 9)
        path = self.dir / "single.ase"
        write_aseprite(str(path), [("idle", im)], fps=8)
        doc = read_aseprite(str(path))
        self.assertEqual(doc["size"], [17, 9])
        self.assertEqual(doc["color_depth"], 32)
        self.assertEqual(len(doc["frames"]), 1)
        self.assertEqual([layer["name"] for layer in doc["layers"]], ["sprite"])
        self.assertTrue(_same(doc["frames"][0]["image"], im))
        self.assertTrue(_same(doc["frames"][0]["layer_images"]["sprite"], im))

    def test_uncompressed_cels_round_trip(self) -> None:
        im = _random_sprite(self.rng)
        path = self.dir / "raw.ase"
        write_aseprite(str(path), {"idle": im}, compress=False)
        self.assertTrue(_same(read_aseprite(str(path))["frames"][0]["image"], im))

    def test_partial_alpha_round_trip(self) -> None:
        arr = np.zeros((6, 6, 4), dtype=np.uint8)
        arr[..., 0] = 200
        arr[..., 3] = np.arange(36, dtype=np.uint8).reshape(6, 6) * 7
        arr[arr[..., 3] == 0] = 0
        im = Image.fromarray(arr)
        path = self.dir / "alpha.ase"
        write_aseprite(str(path), {"idle": im})
        self.assertTrue(_same(read_aseprite(str(path))["frames"][0]["image"], im))

    def test_multi_frame_tags_and_durations(self) -> None:
        names = ["idle", "walk_0", "walk_1", "walk_2", "walk_3", "jump"]
        frames = {n: _random_sprite(self.rng) for n in names}
        path = self.dir / "hero.aseprite"
        rep = write_aseprite(str(path), frames, fps=10)
        self.assertEqual(rep["frames"], names)
        doc = read_aseprite(str(path))
        self.assertEqual(len(doc["frames"]), len(names))
        for fr, n in zip(doc["frames"], names):
            self.assertTrue(_same(fr["image"], frames[n]), n)
        tags = {t["name"]: t for t in doc["tags"]}
        self.assertEqual(set(tags), {"idle", "walk", "jump"})
        self.assertEqual((tags["walk"]["from"], tags["walk"]["to"]), (1, 4))
        self.assertEqual((tags["idle"]["from"], tags["idle"]["to"]), (0, 0))
        self.assertTrue(tags["walk"]["loop"])
        self.assertFalse(tags["jump"]["loop"])
        durations = [f["duration_ms"] for f in doc["frames"]]
        # idle plays at half speed (inferred animations), the rest at round(1000 / fps).
        self.assertEqual(durations, [round(1000 / 5)] + [round(1000 / 10)] * 5)
        self.assertEqual(durations, rep["durations_ms"])

    def test_explicit_animations_reorder_frames(self) -> None:
        frames = {n: _random_sprite(self.rng) for n in ["a", "b", "c", "d"]}
        anims = {"spin": {"frames": ["d", "a"], "fps": 4, "loop": True}, "blink": ["b", "c"]}
        path = self.dir / "anim.aseprite"
        rep = write_aseprite(str(path), frames, fps=8, animations=anims)
        self.assertEqual(rep["frames"], ["d", "a", "b", "c"])
        doc = read_aseprite(str(path))
        tags = {t["name"]: (t["from"], t["to"]) for t in doc["tags"]}
        self.assertEqual(tags, {"spin": (0, 1), "blink": (2, 3)})
        self.assertEqual([f["duration_ms"] for f in doc["frames"]], [250, 250, 125, 125])
        for fr, n in zip(doc["frames"], rep["frames"]):
            self.assertTrue(_same(fr["image"], frames[n]))

    def test_multi_layer_composite_and_layer_images(self) -> None:
        base = {f"walk_{i}": _random_sprite(self.rng, 8, 8) for i in range(2)}
        over_arr = np.zeros((8, 8, 4), dtype=np.uint8)
        over_arr[2:5, 3:6] = (250, 250, 10, 255)
        overlay = Image.fromarray(over_arr)
        path = self.dir / "layers.aseprite"
        rep = write_aseprite(str(path), base, layers=[("fx", {"walk_1": overlay})])
        self.assertEqual(rep["layers"], ["sprite", "fx"])
        doc = read_aseprite(str(path))
        self.assertEqual([layer["name"] for layer in doc["layers"]], ["sprite", "fx"])
        f0, f1 = doc["frames"]
        self.assertTrue(_same(f0["image"], base["walk_0"]))
        self.assertTrue(_same(f0["layer_images"]["sprite"], base["walk_0"]))
        self.assertEqual(f0["layer_images"]["fx"].getbbox(), None)
        expected = base["walk_1"].copy()
        expected.alpha_composite(overlay)
        self.assertTrue(_same(f1["image"], expected))
        self.assertTrue(_same(f1["layer_images"]["fx"], overlay))

    def test_palette_chunk_preserved_rgba(self) -> None:
        pal = [tuple(c) for c in sorted(load_palette_set(BRICK_PAL))]
        im = _random_sprite(self.rng, colors=pal)
        path = self.dir / "pal.aseprite"
        rep = write_aseprite(str(path), {"idle": im}, palette=pal)
        self.assertEqual(rep["palette_size"], len(pal))
        doc = read_aseprite(str(path))
        self.assertEqual(doc["palette"], pal)
        self.assertTrue(_same(doc["frames"][0]["image"], im))

    def test_indexed_8bpp_round_trip(self) -> None:
        pal = [(0, 0, 0), (200, 30, 30), (30, 200, 30), (30, 30, 200), (250, 250, 250)]
        frames = {f"run_{i}": _random_sprite(self.rng, 9, 7, colors=pal) for i in range(3)}
        path = self.dir / "indexed.aseprite"
        rep = write_aseprite(str(path), frames, palette=pal, color_depth=8)
        self.assertEqual(rep["palette_snapped_pixels"], 0)
        data = path.read_bytes()
        self.assertEqual(struct.unpack_from("<H", data, 12)[0], 8)
        doc = read_aseprite(str(path))
        self.assertEqual(doc["color_depth"], 8)
        self.assertEqual(doc["transparent_index"], 0)
        self.assertEqual(doc["palette"][1:], pal)
        self.assertEqual(doc["palette_rgba"][0][3], 0)
        for fr, n in zip(doc["frames"], frames):
            self.assertTrue(_same(fr["image"], frames[n]), n)
        self.assertEqual([t["name"] for t in doc["tags"]], ["run"])

    def test_rejects_bad_magic(self) -> None:
        path = self.dir / "bad.ase"
        path.write_bytes(b"\0" * 200)
        with self.assertRaises(ValueError):
            read_aseprite(str(path))

    def test_export_to_pngs(self) -> None:
        names = ["idle", "walk_0", "walk_1", "walk_2"]
        frames = {n: _random_sprite(self.rng) for n in names}
        path = self.dir / "hero.aseprite"
        write_aseprite(str(path), frames, fps=8)
        out = self.dir / "pngs"
        rep = export_aseprite_to_pngs(str(path), str(out), prefix="hero")
        expected = ["hero_idle.png", "hero_walk_0.png", "hero_walk_1.png", "hero_walk_2.png"]
        self.assertEqual([Path(p).name for p in rep["files"]], expected)
        json.dumps({k: v for k, v in rep.items()})  # JSON-friendly report
        for fname, n in zip(expected, names):
            with Image.open(out / fname) as im:
                self.assertTrue(_same(im, frames[n]))
        self.assertEqual(rep["animations"]["walk"]["frames"], ["walk_0", "walk_1", "walk_2"])
        self.assertEqual(rep["animations"]["walk"]["fps"], 8)

        # Untagged frames fall back to frame_<i>.png.
        plain = self.dir / "plain.aseprite"
        write_aseprite(str(plain), {"a": frames["idle"], "b": frames["walk_0"]}, animations={"only": ["a"]})
        rep2 = export_aseprite_to_pngs(str(plain), str(self.dir / "plain"))
        self.assertEqual([Path(p).name for p in rep2["files"]], ["only.png", "frame_1.png"])
        self.assertEqual(rep2["untagged_frames"], ["frame_1"])


class AutotileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_blob47_mask_set(self) -> None:
        masks = blob47_masks()
        self.assertEqual(len(masks), 47)
        self.assertEqual(len({canonical_blob47(m) for m in range(256)}), 47)
        self.assertIn(0, masks)
        self.assertIn(255, masks)

    def _check_sheet(self, sheet: Image.Image, meta: dict, n_tiles: int, palette) -> None:
        self.assertEqual(meta["tile_count"], n_tiles)
        self.assertEqual(len(meta["tiles"]), n_tiles)
        self.assertEqual(sheet.size, tuple(meta["sheet_size"]))
        self.assertEqual(len({t["mask"] for t in meta["tiles"]}), n_tiles)
        self.assertEqual(len({tuple(t["atlas"]) for t in meta["tiles"]}), n_tiles)
        rep = lint_image(sheet, palette=palette)
        rules = {e["rule"] for e in rep["errors"]}
        self.assertNotIn("alpha", rules)
        self.assertNotIn("palette", rules)
        alpha = np.asarray(sheet)[..., 3]
        self.assertTrue(set(np.unique(alpha).tolist()) <= {0, 255})

    def test_blob16_sheet(self) -> None:
        base = make_brick(BRICK_PAL)
        sheet, meta = generate_autotile(base, BRICK_PAL, layout="blob16")
        self.assertEqual((meta["columns"], meta["rows"]), (4, 4))
        self.assertEqual(sheet.size, (64, 64))
        self._check_sheet(sheet, meta, 16, BRICK_PAL)
        tile = {t["mask"]: t for t in meta["tiles"]}
        self.assertEqual(tile[5]["atlas"], [1, 1])  # mask == index on the 4x4 sheet
        arr = np.asarray(sheet)
        iso = arr[0:16, 0:16]
        full = arr[48:64, 48:64]  # mask 15 = all four sides connected
        # BC11: every exposed edge is outlined in the terrain's own darkest tone (not #000000); the
        # isolated tile's outer corners are rounded off (transparent).
        base_px = np.asarray(base.convert("RGBA"))
        darkest = min({tuple(c) for c in base_px[..., :3].reshape(-1, 3).tolist()},
                      key=lambda c: 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2])
        self.assertEqual(meta["outline_color"], "dark")
        for edge in (iso[0], iso[:, 0], iso[-1], iso[:, -1]):
            opaque = edge[edge[:, 3] == 255]
            self.assertGreaterEqual(len(opaque), 12)
            self.assertEqual({tuple(c) for c in opaque[:, :3].tolist()}, {darkest})
        self.assertFalse(((arr[..., :3] == 0).all(axis=-1) & (arr[..., 3] == 255)).any(), "no #000000 contour")
        np.testing.assert_array_equal(full, base_px)
        # outline_color="black" restores the v1 #000000 line on the same edge pixels.
        black_sheet, black_meta = generate_autotile(base, BRICK_PAL, layout="blob16", outline_color="black")
        self.assertEqual(black_meta["outline_color"], "black")
        biso = np.asarray(black_sheet)[0:16, 0:16]
        for edge in (biso[0], biso[:, 0]):
            self.assertTrue((edge[edge[:, 3] == 255][:, :3] == 0).all())
        self.assertEqual(set(tile[15]["godot_peering"]), {"top_side", "right_side", "bottom_side", "left_side"})

    def test_blob47_sheet_and_inner_corner_accents(self) -> None:
        base = make_brick(BRICK_PAL)
        sheet, meta = generate_autotile(base, BRICK_PAL, layout="blob47")
        self.assertEqual((meta["columns"], meta["rows"]), (8, 6))
        self.assertEqual(sheet.size, (128, 96))
        self._check_sheet(sheet, meta, 47, BRICK_PAL)
        tiles = {t["mask"]: t for t in meta["tiles"]}
        self.assertEqual(set(tiles), set(blob47_masks()))
        arr = np.asarray(sheet)

        def cell(mask: int) -> np.ndarray:
            x, y, w, h = tiles[mask]["rect"]
            return arr[y : y + h, x : x + w]

        # 255 (fully surrounded) is the untouched interior tile.
        np.testing.assert_array_equal(cell(255), np.asarray(base.convert("RGBA")))
        # All sides but no NE diagonal => only the top-right corner pixel is outlined, in the terrain's
        # darkest tone (BC11; #000000 with outline_color="black").
        darkest = (16, 24, 52)  # nes_cobalt_brick's darkest color, the brick's mortar shadow
        notch = cell(255 & ~2)
        self.assertEqual(tuple(int(v) for v in notch[0, 15, :3]), darkest)
        self.assertNotEqual(tuple(int(v) for v in notch[0, 0, :3]), darkest)
        black_sheet, black_meta = generate_autotile(base, BRICK_PAL, layout="blob47", outline_color="black")
        bx, by, bw, bh = {t["mask"]: t for t in black_meta["tiles"]}[255 & ~2]["rect"]
        self.assertEqual(tuple(np.asarray(black_sheet)[by, bx + 15, :3]), (0, 0, 0))
        diff = (notch != cell(255)).any(axis=-1)
        self.assertTrue(diff[:4, 12:].any())
        self.assertFalse(diff[4:, :].any() or diff[:, :12].any())
        self.assertEqual(len(tiles[255]["godot_peering"]), 8)
        self.assertEqual(tiles[255]["wangid"], [1] * 8)

    def test_autotile_without_palette_uses_own_colors(self) -> None:
        base = make_brick(None)
        own = {tuple(c) for c in np.asarray(base)[..., :3].reshape(-1, 3).tolist()}
        sheet, _ = generate_autotile(base, None, layout="blob47", border_px=1)
        arr = np.asarray(sheet)
        used = {tuple(c) for c in arr[..., :3][arr[..., 3] == 255].reshape(-1, 3).tolist()}
        self.assertTrue(used <= own | {(0, 0, 0)})

    def test_bad_layout(self) -> None:
        with self.assertRaises(ValueError):
            generate_autotile(make_brick(), layout="blob99")

    def test_seam_lint_passes_brick(self) -> None:
        for pal in (None, BRICK_PAL):
            for size in ((16, 16), (32, 32)):
                rep = lint_tile_seams(make_brick(pal, size))
                self.assertTrue(rep["pass"], (pal, size, rep))

    def test_seam_lint_fails_half_red_half_blue(self) -> None:
        arr = np.zeros((16, 16, 4), dtype=np.uint8)
        arr[:, :8] = (255, 0, 0, 255)
        arr[:, 8:] = (0, 0, 255, 255)
        rep = lint_tile_seams(Image.fromarray(arr))
        self.assertFalse(rep["pass"])
        self.assertEqual([e["rule"] for e in rep["errors"]], ["seam_horizontal"])
        self.assertTrue(rep["metrics"]["vertical"]["pass"])
        rep_v = lint_tile_seams(Image.fromarray(np.ascontiguousarray(arr.transpose(1, 0, 2))))
        self.assertEqual([e["rule"] for e in rep_v["errors"]], ["seam_vertical"])

    def test_seam_lint_fails_gradient(self) -> None:
        arr = np.zeros((16, 16, 4), dtype=np.uint8)
        arr[..., 1] = (np.arange(16) * 16)[None, :]
        arr[..., 3] = 255
        self.assertFalse(lint_tile_seams(Image.fromarray(arr))["pass"])

    def test_godot_tileset(self) -> None:
        _, meta = generate_autotile(make_brick(), layout="blob47")
        text = build_godot_tileset("res://assets/terrain_autotile.png", meta)
        # BC13: the atlas is wrapped in a nearest-filtered CanvasTexture (crisp in any project) and the
        # TileSet carries a physics layer with one collision polygon per tile.
        self.assertTrue(text.startswith('[gd_resource type="TileSet" load_steps=4 format=3]'))
        self.assertIn('[ext_resource type="Texture2D" path="res://assets/terrain_autotile.png" id="1_atlas"]', text)
        self.assertIn('[sub_resource type="CanvasTexture" id="CanvasTexture_atlas"]\n'
                      'diffuse_texture = ExtResource("1_atlas")\ntexture_filter = 1\n', text)
        self.assertIn('texture = SubResource("CanvasTexture_atlas")', text)
        self.assertIn("physics_layer_0/collision_layer = 1", text)
        self.assertEqual(text.count("/physics_layer_0/polygon_0/points = "), 47)
        self.assertIn('[sub_resource type="TileSetAtlasSource" id="TileSetAtlasSource_autotile"]', text)
        self.assertIn("texture_region_size = Vector2i(16, 16)", text)
        self.assertIn("tile_size = Vector2i(16, 16)", text)
        self.assertIn("terrain_set_0/mode = 0", text)
        self.assertIn('sources/0 = SubResource("TileSetAtlasSource_autotile")', text)
        self.assertEqual(text.count("/terrain_set = 0"), 47)
        full = next(t for t in meta["tiles"] if t["mask"] == 255)
        c, r = full["atlas"]
        for bit in ("top_side", "top_right_corner", "right_side", "bottom_right_corner",
                    "bottom_side", "bottom_left_corner", "left_side", "top_left_corner"):
            self.assertIn(f"{c}:{r}/0/terrains_peering_bit/{bit} = 0", text)
        _, meta16 = generate_autotile(make_brick(), layout="blob16")
        text16 = build_godot_tileset("res://t.png", meta16)
        self.assertIn("terrain_set_0/mode = 2", text16)
        self.assertNotIn("corner", text16)
        self.assertIn("3:3/0/terrains_peering_bit/left_side = 0", text16)

    def test_tiled_tsx_is_valid_xml(self) -> None:
        for layout, n, wtype in (("blob16", 16, "edge"), ("blob47", 47, "mixed")):
            _, meta = generate_autotile(make_brick(), layout=layout)
            root = ET.fromstring(build_tiled_tsx("terrain_autotile.png", meta, name="cave & stone"))
            self.assertEqual(root.tag, "tileset")
            self.assertEqual(root.get("name"), "cave & stone")
            self.assertEqual(root.get("tilewidth"), "16")
            self.assertEqual(int(root.get("tilecount")), meta["columns"] * meta["rows"])
            img = root.find("image")
            self.assertEqual(img.get("source"), "terrain_autotile.png")
            self.assertEqual((int(img.get("width")), int(img.get("height"))), tuple(meta["sheet_size"]))
            wangset = root.find("wangsets/wangset")
            self.assertEqual(wangset.get("type"), wtype)
            self.assertIsNotNone(wangset.find("wangcolor"))
            wtiles = wangset.findall("wangtile")
            self.assertEqual(len(wtiles), n)
            for wt in wtiles:
                self.assertEqual(len(wt.get("wangid").split(",")), 8)

    def test_export_autotile_from_kind(self) -> None:
        out = self.dir / "kind"
        rep = export_autotile("brick", str(out), name="cave", palette_path="nes_cobalt_brick", layout="blob47")
        json.dumps(rep)
        self.assertTrue(rep["pass"], rep)
        self.assertTrue(rep["seam_lint"]["pass"])
        self.assertTrue(rep["sheet_lint"]["binary_alpha"])
        self.assertTrue(rep["sheet_lint"]["palette_locked"])
        self.assertEqual(rep["tile_count"], 47)
        for fname in ("cave_base.png", "cave_autotile.png", "cave_autotile.json", "cave.tres", "cave.tsx"):
            self.assertTrue((out / fname).is_file(), fname)
        meta = json.loads((out / "cave_autotile.json").read_text())
        self.assertEqual(meta["image"], "cave_autotile.png")
        self.assertEqual(len(meta["mask_to_tile"]), 47)
        self.assertEqual(meta["format_version"], 2)
        self.assertEqual(meta["palette"], "nes_cobalt_brick")  # BC13: the palette name, never a path
        # BC13: relative to the .tres by default; godot_res_prefix still forces the res:// form.
        self.assertIn('path="cave_autotile.png"', (out / "cave.tres").read_text())
        self.assertEqual(rep["godot"]["atlas_res_path"], "cave_autotile.png")
        prefixed = export_autotile("brick", str(self.dir / "kind_res"), name="cave", palette_path="nes_cobalt_brick",
                                   layout="blob47", godot_res_prefix="res://assets")
        self.assertEqual(prefixed["godot"]["atlas_res_path"], "res://assets/cave_autotile.png")
        self.assertIn('path="res://assets/cave_autotile.png"', (self.dir / "kind_res" / "cave.tres").read_text())
        ET.fromstring((out / "cave.tsx").read_text())

    def test_export_autotile_from_png_and_formats(self) -> None:
        png = self.dir / "base.png"
        make_brick(None, (32, 32)).save(png)
        out = self.dir / "png"
        rep = export_autotile(str(png), str(out), name="wall", formats=["tiled"], godot_res_prefix="res://tiles")
        self.assertEqual(rep["source_type"], "file")
        self.assertEqual(rep["tile_size"], [32, 32])
        self.assertEqual(rep["tile_count"], 16)
        self.assertTrue((out / "wall.tsx").is_file())
        self.assertFalse((out / "wall.tres").exists())
        self.assertNotIn("godot", rep)

    def test_export_autotile_reports_non_tiling_base(self) -> None:
        arr = np.zeros((16, 16, 4), dtype=np.uint8)
        arr[:, :8] = (255, 0, 0, 255)
        arr[:, 8:] = (0, 0, 255, 255)
        png = self.dir / "bad.png"
        Image.fromarray(arr).save(png)
        rep = export_autotile(str(png), str(self.dir / "bad"), formats=["godot"])
        self.assertFalse(rep["seam_lint"]["pass"])
        self.assertFalse(rep["pass"])

    def test_export_autotile_rejects_unknown(self) -> None:
        with self.assertRaises(ValueError):
            export_autotile("not_a_kind", str(self.dir / "x"))
        with self.assertRaises(ValueError):
            export_autotile("brick", str(self.dir / "x"), formats=["unity"])


if __name__ == "__main__":
    unittest.main()
