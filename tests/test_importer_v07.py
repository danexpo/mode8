"""v0.7 importer + export/CLI wiring tests: sprite-sheet slicing, project import, scene/lighting exports."""
from __future__ import annotations

from mode8.errors import NotFoundError
import contextlib
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from mode8 import cli
from mode8.aseprite import write_aseprite
from mode8.drafts import make_draft_image
from mode8.export import DEFAULT_EXPORT_FORMATS, EXPORT_FORMATS, export_sprites
from mode8.importer import (
    MAX_FRAMES,
    MAX_SHEET_SIDE,
    extract_palette_colors,
    gpl_bytes,
    import_to_project,
    slice_spritesheet,
)
from mode8.lint import add_outer_outline
from mode8.pixelize import load_palette
from mode8.project import Mode8Project, init_project


def _cell(w: int, h: int, color: tuple[int, int, int], shift: int = 0) -> Image.Image:
    """A small outlined blob: black 1px outline around a colored body (moves right by `shift`)."""
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    x0, y0, x1, y1 = 2 + shift, 2, w - 3 + min(shift, 1), h - 2
    for y in range(y0, y1):
        for x in range(x0, min(x1, w - 1)):
            edge = x in (x0, min(x1, w - 1) - 1) or y in (y0, y1 - 1)
            im.putpixel((x, y), (0, 0, 0, 255) if edge else (*color, 255))
    return im


COLORS = [(200, 40, 40), (40, 160, 60), (60, 80, 220), (230, 200, 60), (120, 40, 140), (250, 250, 250)]


def _sheet(cells: list[Image.Image | None], cols: int, cw: int, ch: int, margin: int = 0, spacing: int = 0,
           trailing_margin: bool = True) -> Image.Image:
    rows = (len(cells) + cols - 1) // cols
    w = margin * (2 if trailing_margin else 1) + cols * cw + (cols - 1) * spacing
    h = margin * (2 if trailing_margin else 1) + rows * ch + (rows - 1) * spacing
    sheet = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    for i, cell in enumerate(cells):
        if cell is None:
            continue
        r, c = divmod(i, cols)
        sheet.paste(cell, (margin + c * (cw + spacing), margin + r * (ch + spacing)))
    return sheet


class _TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def save(self, im: Image.Image, name: str) -> str:
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        im.save(path)
        return str(path)


# ---------------------------------------------------------------------------
# slice_spritesheet
# ---------------------------------------------------------------------------

class TestSliceSpritesheet(_TmpCase):
    def test_auto_horizontal_square_strip(self) -> None:
        cells = [_cell(16, 16, COLORS[i], shift=i % 2) for i in range(4)]
        src = self.save(_sheet(cells, 4, 16, 16), "strip.png")
        frames, meta = slice_spritesheet(src)
        self.assertEqual(list(frames), ["frame_00", "frame_01", "frame_02", "frame_03"])
        self.assertEqual(meta["layout"], "horizontal_strip")
        self.assertEqual((meta["cell_size"], meta["cols"], meta["rows"]), ([16, 16], 4, 1))
        self.assertEqual((meta["total_cells"], meta["kept_frames"]), (4, 4))
        for i, im in enumerate(frames.values()):
            self.assertEqual(im.size, (16, 16))
            self.assertEqual(im.mode, "RGBA")
            np.testing.assert_array_equal(np.asarray(im), np.asarray(cells[i]))

    def test_auto_vertical_strip_and_single_frame(self) -> None:
        cells = [_cell(12, 12, COLORS[i]) for i in range(3)]
        src = self.save(_sheet(cells, 1, 12, 12), "vstrip.png")
        frames, meta = slice_spritesheet(src)
        self.assertEqual((meta["layout"], meta["cols"], meta["rows"], meta["cell_size"]), ("vertical_strip", 1, 3, [12, 12]))
        self.assertEqual(len(frames), 3)
        single = self.save(_cell(20, 30, COLORS[0]), "single.png")
        frames, meta = slice_spritesheet(single)
        self.assertEqual((meta["layout"], list(frames), meta["cell_size"]), ("single", ["frame_00"], [20, 30]))

    def test_explicit_cell_size_with_margin_and_spacing(self) -> None:
        cells = [_cell(10, 14, COLORS[i % 6], shift=i % 3) for i in range(6)]
        sheet = _sheet(cells, 3, 10, 14, margin=2, spacing=1)
        src = self.save(sheet, "grid.png")
        frames, meta = slice_spritesheet(src, cell_size=(10, 14), margin=2, spacing=1)
        self.assertEqual((meta["cols"], meta["rows"], meta["layout"]), (3, 2, "cell_size"))
        self.assertEqual(len(frames), 6)
        for got, want in zip(frames.values(), cells):
            np.testing.assert_array_equal(np.asarray(got), np.asarray(want))
        # a sheet with only a leading margin still yields every full cell
        lead = self.save(_sheet(cells, 3, 10, 14, margin=2, spacing=1, trailing_margin=False), "lead.png")
        frames2, meta2 = slice_spritesheet(lead, cell_size=(10, 14), margin=2, spacing=1)
        self.assertEqual((meta2["cols"], meta2["rows"]), (3, 2))
        for got, want in zip(frames2.values(), cells):
            np.testing.assert_array_equal(np.asarray(got), np.asarray(want))

    def test_explicit_cols_rows_grid(self) -> None:
        cells = [_cell(8, 12, COLORS[i % 6]) for i in range(8)]
        src = self.save(_sheet(cells, 4, 8, 12, margin=1, spacing=2), "g.png")
        frames, meta = slice_spritesheet(src, cols=4, rows=2, margin=1, spacing=2)
        self.assertEqual((meta["cell_size"], meta["cols"], meta["rows"], meta["layout"]), ([8, 12], 4, 2, "grid"))
        for got, want in zip(frames.values(), cells):
            np.testing.assert_array_equal(np.asarray(got), np.asarray(want))
        # cols alone on a non-square sheet: one row of cells as tall as the sheet
        frames, meta = slice_spritesheet(self.save(_sheet(cells[:4], 4, 8, 12), "row.png"), cols=4)
        self.assertEqual((meta["cell_size"], meta["rows"]), ([8, 12], 1))
        # cols alone on a square-cell grid: square cells
        sq = [_cell(8, 8, COLORS[i % 6]) for i in range(8)]
        frames, meta = slice_spritesheet(self.save(_sheet(sq, 4, 8, 8), "sq.png"), cols=4)
        self.assertEqual((meta["cell_size"], meta["cols"], meta["rows"]), ([8, 8], 4, 2))
        # rows alone
        frames, meta = slice_spritesheet(self.save(_sheet(sq, 4, 8, 8), "sq2.png"), rows=2)
        self.assertEqual((meta["cell_size"], meta["cols"], meta["rows"]), ([8, 8], 4, 2))

    def test_skip_empty_and_keep_empty(self) -> None:
        cells = [_cell(16, 16, COLORS[0]), None, _cell(16, 16, COLORS[1]), None]
        sheet = _sheet(cells, 4, 16, 16)
        # a faint (alpha < 128) speck does not make a cell "non-empty"
        sheet.putpixel((16 + 5, 5), (255, 255, 255, 100))
        src = self.save(sheet, "gaps.png")
        frames, meta = slice_spritesheet(src)
        self.assertEqual((len(frames), meta["kept_frames"], meta["total_cells"]), (2, 2, 4))
        self.assertEqual(meta["empty_cells"], [1, 3])
        frames, meta = slice_spritesheet(src, skip_empty=False)
        self.assertEqual((len(frames), meta["empty_cells"]), (4, []))
        blank = self.save(Image.new("RGBA", (32, 16), (0, 0, 0, 0)), "blank.png")
        with self.assertRaisesRegex(ValueError, "empty"):
            slice_spritesheet(blank)

    def test_names(self) -> None:
        src = self.save(_sheet([_cell(16, 16, COLORS[i]) for i in range(3)], 3, 16, 16), "n.png")
        frames, _ = slice_spritesheet(src, names=["idle", "walk_0", "walk_1"])
        self.assertEqual(list(frames), ["idle", "walk_0", "walk_1"])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            slice_spritesheet(src, names=["a", "a", "b"])
        with self.assertRaisesRegex(ValueError, "2 frame name"):
            slice_spritesheet(src, names=["a", "b"])
        for bad in (["../x", "b", "c"], ["a/b", "b", "c"], ["", "b", "c"], ["_x", "b", "c"]):
            with self.subTest(names=bad), self.assertRaises(ValueError):
                slice_spritesheet(src, names=bad)
        with self.assertRaises(ValueError):
            slice_spritesheet(src, names="idle,walk")  # type: ignore[arg-type]

    def test_invalid_arguments(self) -> None:
        src = self.save(_sheet([_cell(16, 16, COLORS[i]) for i in range(4)], 4, 16, 16), "s.png")
        bad_calls = [
            dict(margin=-1, cell_size=(16, 16)),
            dict(spacing=-2, cell_size=(16, 16)),
            dict(cell_size=(0, 16)),
            dict(cell_size=(16, -1)),
            dict(cell_size=(16,)),
            dict(cell_size=(128, 16)),  # bigger than the sheet
            dict(cols=0),
            dict(rows=-1),
            dict(cols=3),  # 64 px does not split into 3 columns
            dict(cols=5, cell_size=(16, 16)),  # grid does not fit
            dict(margin=2),  # margin without a layout
            dict(cell_size=(16.5, 16)),
        ]
        for kw in bad_calls:
            with self.subTest(**{k: str(v) for k, v in kw.items()}), self.assertRaises(ValueError):
                slice_spritesheet(src, **kw)

    def test_frame_cap(self) -> None:
        n = MAX_FRAMES + 1
        sheet = Image.new("RGBA", (n * 2, 2), (10, 200, 30, 255))
        src = self.save(sheet, "huge.png")
        with self.assertRaisesRegex(ValueError, str(MAX_FRAMES)):
            slice_spritesheet(src, cell_size=(2, 2))
        frames, meta = slice_spritesheet(self.save(Image.new("RGBA", (MAX_FRAMES * 2, 2), (10, 200, 30, 255)), "cap.png"),
                                         cell_size=(2, 2))
        self.assertEqual(len(frames), MAX_FRAMES)
        self.assertEqual(list(frames)[-1], "frame_255")


# ---------------------------------------------------------------------------
# palette helpers
# ---------------------------------------------------------------------------

class TestPaletteHelpers(_TmpCase):
    def test_extract_sorted_dark_to_light_without_black(self) -> None:
        im = Image.new("RGBA", (4, 1), (0, 0, 0, 0))
        im.putpixel((0, 0), (250, 250, 250, 255))
        im.putpixel((1, 0), (0, 0, 0, 255))
        im.putpixel((2, 0), (20, 30, 40, 255))
        im.putpixel((3, 0), (120, 10, 10, 90))  # translucent: ignored
        self.assertEqual(extract_palette_colors([im]), [(20, 30, 40), (250, 250, 250)])
        noisy = np.dstack([np.arange(300).reshape(1, 300) % 256, np.arange(300).reshape(1, 300) // 256 + 1,
                           np.full((1, 300), 7)]).astype(np.uint8)
        with self.assertRaisesRegex(ValueError, "distinct"):
            extract_palette_colors([Image.fromarray(noisy)])
        self.assertEqual(len(extract_palette_colors([Image.fromarray(noisy[:, :256])])), 256)

    def test_gpl_round_trips_through_load_palette(self) -> None:
        cols = [(1, 2, 3), (200, 100, 50)]
        path = self.tmp / "p.gpl"
        path.write_bytes(gpl_bytes(cols, "weird\nname\x00"))
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("GIMP Palette\nName: weird name"))
        self.assertEqual([tuple(int(v) for v in c) for c in load_palette(str(path))], cols)


# ---------------------------------------------------------------------------
# import_to_project
# ---------------------------------------------------------------------------

class TestImportToProject(_TmpCase):
    def _strip(self, n: int = 4, name: str = "walk.png") -> str:
        return self.save(_sheet([_cell(16, 16, COLORS[i % 6], shift=i % 2) for i in range(n)], n, 16, 16), name)

    def test_png_strip_creates_project_palette_master_and_frames(self) -> None:
        src = self._strip()
        root = self.tmp / "proj"
        res = import_to_project(src, str(root), "hero", frame_names=["idle", "walk_0", "walk_1", "walk_2"])
        self.assertTrue(res["ok"])
        self.assertTrue(res["project_initialized"])
        self.assertTrue((root / "mode8.toml").is_file())
        self.assertEqual((res["source_type"], res["frame_count"], res["size"]), ("spritesheet", 4, [16, 16]))
        self.assertEqual((res["palette"], res["palette_created"], res["palette_path"]),
                         ("hero", True, "palettes/hero.gpl"))
        self.assertEqual(res["master_frame"], "idle")
        self.assertEqual(set(res["animations"]), {"idle", "walk"})
        self.assertEqual(res["animations"]["walk"]["frames"], ["walk_0", "walk_1", "walk_2"])
        json.dumps(res)
        # palette: every opaque non-black color, dark -> light, no #000000
        pal = [tuple(int(v) for v in c) for c in load_palette(str(root / "palettes" / "hero.gpl"))]
        self.assertEqual(sorted(pal), sorted(COLORS[:4]))
        lum = [0.299 * r + 0.587 * g + 0.114 * b for r, g, b in pal]
        self.assertEqual(lum, sorted(lum))
        self.assertNotIn((0, 0, 0), pal)
        # asset files
        project = Mode8Project(root)
        a = project.get_asset("hero")
        self.assertEqual(a["palette"], "hero")
        self.assertEqual(a["frames"], ["idle", "walk_0", "walk_1", "walk_2"])
        self.assertFalse(a["stale"])
        master = np.asarray(Image.open(root / "assets/hero/master.png").convert("RGBA"))
        np.testing.assert_array_equal(master, np.asarray(Image.open(root / "assets/hero/frames/idle.png").convert("RGBA")))
        sc = a["sidecar"]
        self.assertEqual(sc["source"], "import")
        self.assertEqual(sc["import"]["source_type"], "spritesheet")
        self.assertEqual(sc["import"]["source_file"], "walk.png")  # no absolute paths in the sidecar
        self.assertNotIn(str(self.tmp), json.dumps(sc))
        self.assertEqual(sc["frames"]["rig"], "imported")
        self.assertEqual(sc["frames"]["animations"], res["animations"])
        self.assertEqual(set(sc["frames"]["rig_sha256"]), set(a["frames"]))
        for sha in sc["frames"]["rig_sha256"].values():
            self.assertTrue(project.snapshot_path(sha).is_file())
        hist = project.history("hero")
        self.assertEqual([e["op"] for e in hist], ["create_asset"])
        self.assertEqual(hist[0]["actor"], "cli")

    def test_bundled_palette_and_existing_project(self) -> None:
        root = self.tmp / "proj"
        init_project(root, name="keep-me")
        res = import_to_project(self._strip(), str(root), "hero", palette="nes_crimson_hero", actor="agent",
                                art_type="sprite", fps=12)
        self.assertFalse(res["project_initialized"])
        self.assertEqual((res["palette"], res["palette_created"]), ("nes_crimson_hero", False))
        self.assertFalse((root / "palettes" / "hero.gpl").exists())
        self.assertEqual(Mode8Project(root).load_config()["name"], "keep-me")
        sc = Mode8Project(root)._read_sidecar("hero")
        self.assertEqual((sc["palette"], sc["art_type"]), ("nes_crimson_hero", "sprite"))
        self.assertEqual(res["animations"]["frame"]["fps"], 12)
        self.assertEqual(Mode8Project(root).history("hero")[0]["actor"], "agent")
        with self.assertRaises(FileExistsError):
            import_to_project(self._strip(), str(root), "hero")
        # a project-local palette resolves too
        (root / "palettes" / "mine.gpl").write_bytes(gpl_bytes([(1, 2, 3)], "mine"))
        res = import_to_project(self._strip(), str(root), "hero2", palette="mine")
        self.assertEqual((res["palette"], res["palette_created"]), ("mine", False))

    def test_named_new_palette_and_name_collisions(self) -> None:
        root = self.tmp / "proj"
        res = import_to_project(self._strip(), str(root), "a1", palette="fresh_pal")
        self.assertEqual((res["palette"], res["palette_created"]), ("fresh_pal", True))
        self.assertTrue((root / "palettes" / "fresh_pal.gpl").is_file())
        # palettes/<asset>.gpl already holds different colors: never clobbered
        (root / "palettes" / "b1.gpl").write_bytes(gpl_bytes([(9, 9, 9)], "b1"))
        res = import_to_project(self._strip(), str(root), "b1")
        self.assertEqual(res["palette"], "b1_2")
        self.assertEqual([tuple(c) for c in load_palette(str(root / "palettes" / "b1.gpl"))], [(9, 9, 9)])
        with self.assertRaisesRegex(ValueError, "palette name"):
            import_to_project(self._strip(), str(root), "c1", palette="../evil")
        # asset names with '.' map onto a valid palette stem
        res = import_to_project(self._strip(), str(root), "hero.v2")
        self.assertEqual(res["palette"], "hero_v2")

    def test_master_frame_single_frame_and_validation(self) -> None:
        root = self.tmp / "proj"
        res = import_to_project(self._strip(3), str(root), "m", master_frame="frame_02")
        self.assertEqual(res["master_frame"], "frame_02")
        np.testing.assert_array_equal(np.asarray(Image.open(root / "assets/m/master.png")),
                                      np.asarray(Image.open(root / "assets/m/frames/frame_02.png")))
        single = self.save(_cell(16, 20, COLORS[2]), "one.png")
        res = import_to_project(single, str(root), "rock")
        self.assertEqual((res["frame_count"], res["frames_recorded"], res["animations"]), (1, False, {}))
        self.assertFalse((root / "assets/rock/frames").exists())
        self.assertNotIn("frames", Mode8Project(root)._read_sidecar("rock"))
        for kw, exc in ((dict(master_frame="nope"), ValueError), (dict(art_type="hologram"), ValueError),
                        (dict(fps=0), ValueError), (dict(fps=61), ValueError), (dict(actor="robot"), ValueError)):
            with self.subTest(**{k: str(v) for k, v in kw.items()}), self.assertRaises(exc):
                import_to_project(self._strip(2), str(root), "x_" + "_".join(kw), **kw)
        with self.assertRaises(ValueError):
            import_to_project(self._strip(), str(root), "../evil")
        with self.assertRaises(NotFoundError):
            import_to_project(str(self.tmp / "missing.png"), str(root), "ghost")
        self.assertFalse((root / "assets" / "ghost").exists())

    def test_too_many_colors_is_rejected_cleanly(self) -> None:
        rgb = np.zeros((20, 20, 4), dtype=np.uint8)
        rgb[..., 0] = np.arange(400).reshape(20, 20) % 256
        rgb[..., 1] = np.arange(400).reshape(20, 20) // 256 + 1
        rgb[..., 3] = 255
        src = self.save(Image.fromarray(rgb), "noisy.png")
        root = self.tmp / "proj"
        with self.assertRaisesRegex(ValueError, "pixelize"):
            import_to_project(src, str(root), "noisy")
        self.assertFalse((root / "assets" / "noisy").exists())
        res = import_to_project(src, str(root), "noisy", palette="nes_crimson_hero")
        self.assertEqual(res["palette"], "nes_crimson_hero")

    def test_aseprite_file_tags_and_fps(self) -> None:
        frames = {
            "idle_0": _cell(16, 16, COLORS[0]),
            "idle_1": _cell(16, 16, COLORS[0], shift=1),
            "walk_0": _cell(16, 16, COLORS[1]),
            "walk_1": _cell(16, 16, COLORS[1], shift=1),
            "walk_2": _cell(16, 16, COLORS[2]),
            "jump": _cell(16, 16, COLORS[3]),
        }
        anims = {"idle": {"frames": ["idle_0", "idle_1"], "fps": 4, "loop": True},
                 "walk": {"frames": ["walk_0", "walk_1", "walk_2"], "fps": 10, "loop": True},
                 "jump": {"frames": ["jump"], "fps": 8, "loop": False}}
        ase = self.tmp / "hero.aseprite"
        write_aseprite(str(ase), frames, fps=8, animations=anims)
        root = self.tmp / "proj"
        res = import_to_project(str(ase), str(root), "hero")
        self.assertEqual(res["source_type"], "aseprite")
        self.assertEqual(res["frames"], ["idle_0", "idle_1", "walk_0", "walk_1", "walk_2", "jump"])
        self.assertEqual(res["master_frame"], "idle_0")
        got = res["animations"]
        self.assertEqual(got["idle"]["frames"], ["idle_0", "idle_1"])
        self.assertEqual(got["idle"]["fps"], 4)
        self.assertEqual(got["walk"]["fps"], 10)
        self.assertEqual(got["jump"]["frames"], ["jump"])
        self.assertFalse(got["jump"]["loop"])
        self.assertIn("tags", res["source_info"])
        p = Mode8Project(root)
        self.assertEqual(p.get_asset("hero")["frames"], sorted(frames))
        self.assertEqual(p._read_sidecar("hero")["frames"]["animations"], got)
        for fname, im in frames.items():
            np.testing.assert_array_equal(np.asarray(Image.open(root / f"assets/hero/frames/{fname}.png").convert("RGBA")),
                                          np.asarray(im))
        # untagged documents become frame_NN with an inferred animation at the document fps
        doc = {"size": [8, 8], "color_depth": 32, "layers": [{"name": "sprite"}], "tags": [], "warnings": [],
               "frames": [{"index": i, "duration_ms": 200, "image": _cell(8, 8, COLORS[i])} for i in range(3)]}
        with mock.patch("mode8.aseprite.read_aseprite", return_value=doc):
            res = import_to_project(str(ase), str(root), "plain")
        self.assertEqual(res["fps"], 5)
        self.assertEqual(res["frames"], ["frame_00", "frame_01", "frame_02"])
        self.assertEqual(res["animations"], {"frame": {"frames": ["frame_00", "frame_01", "frame_02"], "fps": 5,
                                                       "loop": True}})
        # duplicate tag names stay distinct animations
        doc["tags"] = [{"name": "hit", "from": 0, "to": 0, "direction": "forward", "loop": False},
                       {"name": "hit", "from": 1, "to": 2, "direction": "reverse", "loop": True}]
        with mock.patch("mode8.aseprite.read_aseprite", return_value=doc):
            res = import_to_project(str(ase), str(root), "hits")
        self.assertEqual(res["animations"]["hit"]["frames"], ["hit"])
        self.assertEqual(res["animations"]["hit_2"]["frames"], ["hit_2_0", "hit_2_1"])
        np.testing.assert_array_equal(np.asarray(Image.open(root / "assets/hits/frames/hit_2_0.png").convert("RGBA")),
                                      np.asarray(doc["frames"][2]["image"]))  # reverse tag order

    def test_png_directory_strips_prefix_and_infers_animations(self) -> None:
        d = self.tmp / "frames"
        d.mkdir()
        names = ["idle", "walk_0", "walk_1", "walk_2", "walk_10", "attack"]
        for i, n in enumerate(names):
            _cell(16, 18, COLORS[i % 6], shift=i % 2).save(d / f"hero_{n}.png")
        (d / "notes.txt").write_text("ignored", encoding="utf-8")
        root = self.tmp / "proj"
        res = import_to_project(str(d), str(root), "hero", fps=6)
        self.assertEqual(res["source_type"], "png_dir")
        self.assertEqual(set(res["frames"]), set(names))
        self.assertEqual(res["master_frame"], "idle")
        self.assertEqual(res["animations"]["walk"]["frames"], ["walk_0", "walk_1", "walk_2", "walk_10"])
        self.assertEqual(res["animations"]["walk"]["fps"], 6)
        self.assertEqual(res["animations"]["idle"]["fps"], 3)
        self.assertFalse(res["animations"]["attack"]["loop"])
        np.testing.assert_array_equal(np.asarray(Image.open(root / "assets/hero/master.png")),
                                      np.asarray(Image.open(d / "hero_idle.png")))
        # mismatched frame sizes are rejected before anything is written
        bad = self.tmp / "bad"
        bad.mkdir()
        _cell(16, 16, COLORS[0]).save(bad / "a_0.png")
        _cell(20, 16, COLORS[0]).save(bad / "a_1.png")
        with self.assertRaisesRegex(ValueError, "share one size"):
            import_to_project(str(bad), str(root), "bad")
        self.assertFalse((root / "assets" / "bad").exists())
        empty = self.tmp / "empty"
        empty.mkdir()
        with self.assertRaisesRegex(ValueError, "no PNG"):
            import_to_project(str(empty), str(root), "empty")

    def _assert_nothing_written(self, root: Path, asset: str) -> None:
        self.assertFalse((root / "mode8.toml").exists())
        self.assertFalse((root / "assets" / asset).exists())
        self.assertFalse((root / "palettes").exists())

    def test_bad_png_frame_names_rejected_before_project_is_touched(self) -> None:
        for i, stems in enumerate((["a b", "c"], ["x..y", "z"], ["-lead", "ok"])):
            with self.subTest(stems=stems):
                d = self.tmp / f"bad_names_{i}"
                d.mkdir()
                for n in stems:
                    _cell(12, 12, COLORS[0]).save(d / f"{n}.png")
                root = self.tmp / f"proj_{i}"
                with self.assertRaisesRegex(ValueError, "invalid frame name"):
                    import_to_project(str(d), str(root), "hero")
                self._assert_nothing_written(root, "hero")
                # explicit frame names rescue the same folder
                res = import_to_project(str(d), str(root), "hero", frame_names=["f0", "f1"])
                self.assertEqual(sorted(res["frames"]), ["f0", "f1"])

    def test_aseprite_tag_names_with_dotdot_are_sanitized(self) -> None:
        frames = {"a_0": _cell(12, 12, COLORS[0]), "a_1": _cell(12, 12, COLORS[1])}
        ase = self.tmp / "dots.aseprite"
        write_aseprite(str(ase), frames, fps=8, animations={"slash..up": {"frames": ["a_0", "a_1"], "fps": 8}})
        root = self.tmp / "proj"
        res = import_to_project(str(ase), str(root), "dots")
        self.assertEqual(res["frames"], ["slash.up_0", "slash.up_1"])
        self.assertTrue(all(".." not in f for f in res["frames"]))
        from mode8.importer import _safe_frame_stem

        for raw, want in (("a..b", "a.b"), ("..", "tag"), ("x...y_", "x.y"), ("  ", "tag"), ("ok-1", "ok-1")):
            self.assertEqual(_safe_frame_stem(raw), want, raw)

    def test_oversized_sheet_rejected_before_decoding(self) -> None:
        src = self.save(Image.new("RGBA", (MAX_SHEET_SIDE + 1, 1)), "huge.png")
        root = self.tmp / "proj"
        with mock.patch.object(Image.Image, "convert", side_effect=AssertionError("pixels were decoded")):
            with self.assertRaisesRegex(ValueError, "side limit"):
                slice_spritesheet(src)
            with self.assertRaisesRegex(ValueError, "side limit"):
                import_to_project(src, str(root), "huge")
            with self.assertRaisesRegex(ValueError, "side limit"):
                slice_spritesheet(Image.new("RGBA", (1, MAX_SHEET_SIDE + 1)))
        self._assert_nothing_written(root, "huge")

    def test_oversized_png_folder_frame_rejected(self) -> None:
        d = self.tmp / "big"
        d.mkdir()
        Image.new("RGBA", (MAX_SHEET_SIDE + 1, 1)).save(d / "a_0.png")
        Image.new("RGBA", (MAX_SHEET_SIDE + 1, 1)).save(d / "a_1.png")
        root = self.tmp / "proj"
        with mock.patch.object(Image.Image, "convert", side_effect=AssertionError("pixels were decoded")):
            with self.assertRaisesRegex(ValueError, "side limit"):
                import_to_project(str(d), str(root), "big")
        self._assert_nothing_written(root, "big")

    def test_aseprite_header_limits_checked_before_parsing(self) -> None:
        def header(frames: int, w: int, h: int, magic: int = 0xA5E0) -> bytes:
            return struct.pack("<IHHHH", 128, magic, frames, w, h) + b"\0" * 116

        cases = ((header(MAX_FRAMES + 1, 16, 16), "at most"), (header(1, MAX_SHEET_SIDE + 1, 16), "side limit"),
                 (header(1, 16, MAX_SHEET_SIDE + 1), "side limit"), (header(1, 16, 16, magic=0x1234), "magic"),
                 (b"\0" * 6, "too small"))
        for i, (data, msg) in enumerate(cases):
            with self.subTest(msg=msg, i=i):
                ase = self.tmp / f"bad_{i}.aseprite"
                ase.write_bytes(data)
                root = self.tmp / f"proj_{i}"
                with mock.patch("mode8.aseprite.read_aseprite", side_effect=AssertionError("parsed")) as spy:
                    with self.assertRaisesRegex(ValueError, msg):
                        import_to_project(str(ase), str(root), "bad")
                spy.assert_not_called()
                self._assert_nothing_written(root, "bad")

    def test_bad_master_frame_rejected_before_project_is_touched(self) -> None:
        root = self.tmp / "proj"
        with self.assertRaisesRegex(ValueError, "master_frame"):
            import_to_project(self._strip(), str(root), "hero", master_frame="nope")
        self._assert_nothing_written(root, "hero")

    def test_imported_asset_exports_with_its_animations(self) -> None:
        root = self.tmp / "proj"
        import_to_project(self._strip(), str(root), "hero", frame_names=["idle", "walk_0", "walk_1", "walk_2"])
        fdir = root / "assets/hero/frames"
        res = export_sprites(str(fdir), str(self.tmp / "exp"), name="hero", formats=["atlas"])
        self.assertEqual(set(res["animations"]), {"idle", "walk"})


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _run_cli(argv: list[str]) -> tuple[int, dict]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cli.main(argv)
    return code, json.loads(buf.getvalue().strip().splitlines()[-1])


class TestCli(_TmpCase):
    def test_mode8_import_sheet(self) -> None:
        cells = [_cell(10, 12, COLORS[i % 6]) for i in range(6)]
        src = self.save(_sheet(cells + [None, None], 4, 10, 12, margin=1, spacing=1), "grid.png")
        root = self.tmp / "proj"
        code, res = _run_cli(["import", src, "--project-root", str(root), "--name", "slime", "--cell-size", "10x12",
                              "--margin", "1", "--spacing", "1", "--fps", "10", "--art-type", "sprite"])
        self.assertEqual(code, 0, res)
        self.assertEqual((res["frame_count"], res["sheet"]["total_cells"], res["sheet"]["empty_cells"]), (6, 8, [6, 7]))
        self.assertTrue((root / "mode8.toml").is_file())
        self.assertTrue((root / "palettes" / "slime.gpl").is_file())
        self.assertEqual(len(list((root / "assets/slime/frames").glob("*.png"))), 6)
        code, res = _run_cli(["import", src, "--project-root", str(root), "--name", "slime2", "--cols", "4", "--rows", "2",
                              "--margin", "1", "--spacing", "1", "--keep-empty", "--palette", "slime",
                              "--frame-names", ",".join(f"f{i}" for i in range(8)), "--master-frame", "f3"])
        self.assertEqual(code, 0, res)
        self.assertEqual((res["frame_count"], res["palette"], res["master_frame"]), (8, "slime", "f3"))
        # an existing asset name is bad input: AssetExistsError, exit code 2 (1.0.1; was FileExistsError / 3)
        code, res = _run_cli(["import", src, "--project-root", str(root), "--name", "slime"])
        self.assertEqual(code, 2)
        self.assertEqual((res["error"]["type"], res["error"]["asset"]), ("AssetExistsError", "slime"))
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()), \
                self.assertRaises(SystemExit):
            cli.main(["import", src, "--name", "x", "--cols", "0"])
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()), \
                self.assertRaises(SystemExit):
            cli.main(["import", src, "--name", "x", "--cell-size", "10"])

    def test_mode8_maps_and_export_formats(self) -> None:
        hero = add_outer_outline(make_draft_image("humanoid_right", None, None))
        src = self.save(hero, "hero.png")
        code, res = _run_cli(["maps", src, "--out-dir", str(self.tmp / "maps"), "--bevel", "1.5", "--levels", "4"])
        self.assertEqual(code, 0, res)
        self.assertTrue(res["files"])
        self.assertTrue(all(Path(f).is_file() for f in res["files"]))
        code, res = _run_cli(["export", src, "--out-dir", str(self.tmp / "exp"), "--name", "hero",
                              "--formats", "atlas,godot_scene,normal,emission", "--emissive", "auto"])
        self.assertEqual(code, 0, res)
        names = {Path(f).name for f in res["files"]}
        self.assertTrue({"hero_atlas.png", "hero_atlas.json", "hero.tres", "hero.tscn"} <= names, names)
        self.assertTrue(any(n.endswith(".gdshader") for n in names))
        code, res = _run_cli(["export", src, "--out-dir", str(self.tmp / "exp2"), "--formats", "flash"])
        self.assertEqual(code, 2)  # InputError


# ---------------------------------------------------------------------------
# export_sprites: godot_scene / normal / emission
# ---------------------------------------------------------------------------

class TestExportFormats(_TmpCase):
    def _frames_dir(self) -> Path:
        d = self.tmp / "frames"
        d.mkdir()
        for i, n in enumerate(["idle", "walk_0", "walk_1", "attack"]):
            _cell(16, 20, COLORS[i], shift=i % 2).save(d / f"hero_{n}.png")
        return d

    def test_format_constants_and_default_unchanged(self) -> None:
        from mode8.engines import ENGINE_FORMATS

        self.assertEqual(EXPORT_FORMATS, ("atlas", "godot", "gif", "godot_scene", "normal", "emission") + ENGINE_FORMATS)
        self.assertEqual(DEFAULT_EXPORT_FORMATS, ("atlas", "godot", "gif"))
        res = export_sprites(str(self._frames_dir()), str(self.tmp / "out"), name="hero")
        self.assertEqual(res["formats"], ["atlas", "godot", "gif"])
        # BC17: plus one GIF per animation (<name>_<anim>.gif); <name>.gif is the idle loop.
        self.assertEqual({Path(f).name for f in res["files"]},
                         {"hero_atlas.png", "hero_atlas.json", "hero.tres", "hero.gif",
                          "hero_idle.gif", "hero_walk.gif", "hero_attack.gif"})
        self.assertNotIn("godot_scene", res)
        self.assertNotIn("maps", res)

    def test_godot_scene_forces_atlas_and_tres_and_embeds_boxes(self) -> None:
        d = self._frames_dir()
        out = self.tmp / "scene"
        res = export_sprites(str(d), str(out), name="hero", formats=["godot_scene"])
        names = {Path(f).name for f in res["files"]}
        # BC13: a character scene (idle/walk/attack frames) also gets the shared mode8_actor.gd script.
        self.assertEqual(names, {"hero_atlas.png", "hero.tres", "hero.tscn", "mode8_actor.gd"})
        self.assertEqual(res["godot_scene"]["kind"], "character")
        self.assertIsNone(res["atlas"]["json"])
        tscn = (out / "hero.tscn").read_text(encoding="utf-8")
        self.assertIn('path="hero.tres"', tscn)  # BC13: relative to the scene by default
        self.assertIn('path="mode8_actor.gd"', tscn)
        self.assertEqual(res["godot_scene"]["tscn"], str(out / "hero.tscn"))
        self.assertEqual(len(res["godot_scene"]["pivot"]), 2)
        res = export_sprites(str(d), str(self.tmp / "scene2"), name="hero", formats=["atlas", "godot_scene"],
                             godot_res_prefix="res://chars/")
        meta = json.loads((self.tmp / "scene2" / "hero_atlas.json").read_text(encoding="utf-8"))
        self.assertIn("boxes", meta)
        self.assertEqual(meta["boxes"], json.loads(json.dumps(res["godot_scene"]["boxes"])))
        self.assertIn('path="res://chars/hero.tres"', (self.tmp / "scene2" / "hero.tscn").read_text(encoding="utf-8"))

    def test_scene_forwards_parts_legend_facing_and_master(self) -> None:
        d = self._frames_dir()
        parts = self.save(Image.new("L", (16, 20), 0), "parts.png")
        master = self.save(_cell(16, 20, COLORS[0]), "master.png")
        legend = {"rig": "humanoid", "parts": {"1": "body"}}
        import mode8.boxes as boxes

        with mock.patch.object(boxes, "export_godot_scene", wraps=boxes.export_godot_scene) as spy:
            export_sprites(str(d), str(self.tmp / "o"), name="hero", formats=["godot_scene"], parts=parts,
                           parts_legend=legend, facing="left", master=master, fps=12)
        kw = spy.call_args.kwargs
        self.assertEqual((kw["parts_path"], kw["parts_legend"], kw["facing"], kw["fps"]), (parts, legend, "left", 12))
        self.assertEqual(kw["master"].size, (16, 20))
        self.assertEqual(spy.call_args.args[3], "hero.tres")  # BC13: relative to the scene by default
        with self.assertRaisesRegex(ValueError, "part map not found"):  # glossary: "part map"
            export_sprites(str(d), str(self.tmp / "o2"), formats=["godot_scene"], parts=str(self.tmp / "nope.png"))

    def test_normal_and_emission_maps(self) -> None:
        d = self._frames_dir()
        import mode8.maps as maps

        with mock.patch.object(maps, "export_lighting_maps_for_atlas", wraps=maps.export_lighting_maps_for_atlas) as spy:
            res = export_sprites(str(d), str(self.tmp / "n"), name="hero", formats=["normal"], bevel=1.5, levels=4)
        kw = spy.call_args.kwargs
        self.assertEqual((kw["emit_normal"], kw["emit_emission"], kw["bevel"], kw["levels"]), (True, False, 1.5, 4))
        self.assertIn("frames", spy.call_args.args[1])  # the packed atlas metadata
        names = {Path(f).name for f in res["files"]}
        self.assertIn("hero_atlas.png", names)
        self.assertFalse(any(n.endswith(".gdshader") for n in names))
        self.assertTrue(all(Path(f).is_file() for f in res["files"]))
        self.assertIn("maps", res)
        res = export_sprites(str(d), str(self.tmp / "e"), name="hero", formats=["emission"], emissive="#c82828")
        names = {Path(f).name for f in res["files"]}
        self.assertTrue(any(n.endswith(".gdshader") for n in names), names)
        self.assertEqual(len(res["files"]), len(set(res["files"])))
        with Image.open(res["maps"]["emission_atlas"]) as em, Image.open(res["atlas"]["image"]) as atlas:
            self.assertEqual(em.size, atlas.size)

    def test_cast_export_true_uses_default_formats(self) -> None:
        from mode8.inpaint import plan_cast

        member = {"prompt": "a knight", "archetype": "knight_right", "rig": "humanoid"}
        manifest = {"palette": "nes_crimson_hero", "members": [
            {**member, "name": "a"},
            {**member, "name": "b", "export": True},
            {**member, "name": "c", "export": ["atlas", "godot_scene", "normal"]},
            {**member, "name": "d", "export": False},
        ]}
        plan = plan_cast(manifest, str(self.tmp / "cast"))
        jobs = {j["name"]: j for j in plan["jobs"]}
        self.assertEqual(jobs["a"]["export"], list(DEFAULT_EXPORT_FORMATS))  # manifest default export: true
        self.assertEqual(jobs["b"]["export"], list(DEFAULT_EXPORT_FORMATS))
        self.assertNotIn("godot_scene", jobs["b"]["export"])
        self.assertEqual(jobs["c"]["export"], ["atlas", "godot_scene", "normal"])  # explicit opt-in still works
        self.assertEqual(jobs["d"]["export"], [])
        with self.assertRaisesRegex(ValueError, "unknown export format"):
            plan_cast({**manifest, "members": [{**member, "name": "e", "export": ["flash"]}]}, str(self.tmp / "c2"))

    def test_name_and_prefix_validated_before_out_dir_is_created(self) -> None:
        d = self._frames_dir()
        cases = (
            (["godot_scene"], {"name": "../x"}),
            (["godot_scene"], {"name": ".hidden"}),
            (["normal"], {"name": "a b"}),
            (["emission"], {"name": "a..b"}),
            (["normal"], {"name": "x" * 129}),
            (["godot"], {"godot_res_prefix": "assets"}),
            (["godot"], {"godot_res_prefix": 'res://a"b'}),
            (["godot_scene"], {"godot_res_prefix": "res://a\\b"}),
            (["normal"], {"godot_res_prefix": "res://a\nb"}),
            (["emission"], {"godot_res_prefix": "res://a'b"}),
        )
        for i, (formats, kw) in enumerate(cases):
            with self.subTest(formats=formats, kw=kw):
                out = self.tmp / f"bad_{i}"
                with self.assertRaises(ValueError):
                    export_sprites(str(d), str(out), formats=formats, **{"name": "hero", **kw})
                self.assertFalse(out.exists())
        # BC13: None / "" / "relative" all mean the relative default (paths relative to each resource).
        for i, prefix in enumerate((None, "", "relative")):
            res = export_sprites(str(d), str(self.tmp / f"rel_{i}"), name="hero", formats=["godot"],
                                 godot_res_prefix=prefix)
            self.assertEqual(res["godot"]["atlas_res_path"], "hero_atlas.png")
        # non-Godot formats never look at the prefix
        res = export_sprites(str(d), str(self.tmp / "plain"), name="hero", formats=["atlas", "gif"],
                             godot_res_prefix="not-a-res-path")
        self.assertEqual(res["formats"], ["atlas", "gif"])
        # dotted names are fine for every format
        res = export_sprites(str(d), str(self.tmp / "dotted"), name="hero.v2",
                             formats=["atlas", "godot", "godot_scene", "normal", "emission"])
        names = {Path(f).name for f in res["files"]}
        self.assertTrue({"hero.v2_atlas.png", "hero.v2.tres", "hero.v2.tscn", "hero.v2_atlas_n.png",
                         "hero.v2_atlas_e.png"} <= names, names)

    def test_root_res_prefix_keeps_double_slash(self) -> None:
        d = self._frames_dir()
        for prefix in ("res://", "res:///"):
            with self.subTest(prefix=prefix):
                out = self.tmp / f"root_{len(prefix)}"
                res = export_sprites(str(d), str(out), name="hero", godot_res_prefix=prefix,
                                     formats=["godot", "godot_scene", "normal", "emission"])
                self.assertEqual(res["godot"]["atlas_res_path"], "res://hero_atlas.png")
                self.assertIn('path="res://hero_atlas.png"', (out / "hero.tres").read_text(encoding="utf-8"))
                # With a normal map the scene draws the lit SpriteFrames (<name>_lit_frames.tres, T5).
                tscn = (out / "hero.tscn").read_text(encoding="utf-8")
                self.assertIn('path="res://hero_lit_frames.tres"', tscn)
                self.assertIn('path="res://mode8_actor.gd"', tscn)
                lit_frames = (out / "hero_lit_frames.tres").read_text(encoding="utf-8")
                self.assertIn('path="res://hero_atlas.png"', lit_frames)
                self.assertIn('path="res://hero_atlas_n.png"', lit_frames)
                lit = (out / "hero_lit.tres").read_text(encoding="utf-8")
                self.assertIn('path="res://hero_atlas.png"', lit)
                self.assertIn('path="res://hero_atlas_n.png"', lit)
                mat = (out / "hero_emission.tres").read_text(encoding="utf-8")
                self.assertIn('path="res://hero_emission.gdshader"', mat)
                self.assertIn('path="res://hero_atlas_e.png"', mat)
                for f in res["files"]:
                    if f.endswith((".tres", ".tscn")):
                        self.assertNotIn('"res:/h', Path(f).read_text(encoding="utf-8"))

    def test_reexport_into_frames_dir_skips_lighting_atlases(self) -> None:
        d = self._frames_dir()
        first = export_sprites(str(d), str(d), name="hero", formats=["atlas", "normal", "emission"])
        self.assertTrue((d / "hero_atlas_n.png").is_file())
        self.assertTrue((d / "hero_atlas_e.png").is_file())
        again = export_sprites(str(d), str(d), name="hero", formats=["atlas", "normal", "emission"])
        self.assertEqual(again["frames"], first["frames"])
        self.assertEqual(again["frame_count"], 4)
        self.assertFalse(any(Path(p).name.startswith("hero_atlas") for p in again["sources"]), again["sources"])


if __name__ == "__main__":
    unittest.main()
