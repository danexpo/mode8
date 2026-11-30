"""Regression tests for the post-1.0 bug-fix batch, track F2 (art & color)."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mode8 import cli  # noqa: E402
from mode8.aseprite import LAYERED_FRAME_NAME, read_aseprite, write_aseprite, write_aseprite_layers  # noqa: E402
from mode8.autotile import export_autotile  # noqa: E402
from mode8.errors import AssetExistsError, InputError, NotFoundError, error_payload  # noqa: E402
from mode8.importer import _layer_id, import_to_project  # noqa: E402
from mode8.lint import close_interior_black, lint_image  # noqa: E402
from mode8.pixelize import palette_colors, pixelize, srgb_to_oklab  # noqa: E402
from mode8.project import Mode8Project  # noqa: E402
from mode8.quality import check_quality  # noqa: E402
from mode8.recolor import (MAX_INVERSION, auto_color_map, export_palette_shader, recolor_plan,  # noqa: E402
                           recolor_sprites, sprite_colors)
from mode8.starters import TEMPLATES, scaffold_project  # noqa: E402


def run_cli(*argv) -> tuple[int, dict]:
    buf, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
        code = cli.main([str(a) for a in argv])
    out = buf.getvalue().strip().splitlines()
    return code, (json.loads(out[-1]) if out else {})


def _L(c) -> float:
    return float(srgb_to_oklab(np.array([c], dtype=float))[0, 0])


class _Tmp(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class StarterFixture:
    """One platformer starter shared by the tests that need real starter art."""

    _dir: tempfile.TemporaryDirectory | None = None

    @classmethod
    def root(cls) -> Path:
        if cls._dir is None:
            cls._dir = tempfile.TemporaryDirectory()
            scaffold_project(Path(cls._dir.name) / "plat", "platformer")
        return Path(cls._dir.name) / "plat"


def tearDownModule() -> None:  # noqa: N802
    if StarterFixture._dir is not None:
        StarterFixture._dir.cleanup()


# 1 ------------------------------------------------------------------------------------------
class AsepriteIndexedBlackTest(_Tmp):
    def test_outline_black_kept_with_bundled_palette(self) -> None:
        frames = StarterFixture.root() / "assets" / "hero" / "frames"
        pal = [tuple(int(v) for v in c) for c in palette_colors("nes_master_gothic")]
        self.assertNotIn((0, 0, 0), pal)
        ims = {p.stem: Image.open(p).convert("RGBA") for p in sorted(frames.glob("*.png"))}
        out = self.tmp / "hero8.aseprite"
        rep = write_aseprite(str(out), ims, palette=pal, color_depth=8)
        self.assertEqual(rep["palette_snapped_pixels"], 0)
        doc = read_aseprite(str(out))
        for fr in doc["frames"]:
            name = rep["frames"][fr["index"]]
            np.testing.assert_array_equal(np.asarray(fr["image"].convert("RGBA"))[..., :3][np.asarray(ims[name])[..., 3] >= 128],
                                          np.asarray(ims[name])[..., :3][np.asarray(ims[name])[..., 3] >= 128])

    def test_cli_color_depth_8(self) -> None:
        frames = StarterFixture.root() / "assets" / "hero" / "frames"
        code, res = run_cli("aseprite", "export", frames, "--out", self.tmp / "h.aseprite", "--color-depth", "8",
                            "--palette", "nes_master_gothic")
        self.assertEqual(code, 0, res)
        self.assertEqual(res["palette_snapped_pixels"], 0)

    def test_no_black_appended_when_unused(self) -> None:
        im = Image.new("RGBA", (4, 4), (200, 10, 10, 255))
        rep = write_aseprite(str(self.tmp / "r.aseprite"), {"idle": im}, palette=[(200, 10, 10)], color_depth=8)
        self.assertEqual(rep["palette_size"], 2)  # transparent + red


# 2 ------------------------------------------------------------------------------------------
class RecolorLuminanceOrderTest(_Tmp):
    def test_default_source_keeps_lightness_order(self) -> None:
        # T5 (BC-T5a): the recolor maps each material family onto its own destination ramp, so the value order
        # is strict within a family (a darker source color never lands lighter than a lighter one of the same
        # material), and across families a darker color lands lighter by at most MAX_INVERSION (0.2 OKLab L).
        master = StarterFixture.root() / "assets" / "hero" / "master.png"
        src = sprite_colors([str(master)])  # dark -> light
        for target in ("nes_bone_knight", "nes_crimson_hero", "cozy_pastel_rpg", "cyberpunk_neon", "gameboy_dmg"):
            res = recolor_sprites(str(master), str(self.tmp / target), target_palette=target)
            plan = recolor_plan(src, target)
            mapped = {c: tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))
                      for c, h in ((c, res["mapping"]["#%02x%02x%02x" % c]) for c in src)}
            self.assertEqual(mapped, plan["mapping"], target)  # the PNG recolor is the planned mapping
            fam_of = {c: k for k, fam in enumerate(plan["families"]) for c in fam}
            for a in src:
                for b in src:
                    if _L(a) < _L(b) - 1e-9:
                        inv = _L(mapped[a]) - _L(mapped[b])
                        limit = 1e-9 if fam_of[a] == fam_of[b] else MAX_INVERSION + 1e-9
                        self.assertLessEqual(inv, limit, (target, a, b, res["mapping"]))
            self.assertEqual(res["off_palette_pixels"], 0)
        # the darkest navy must not turn into a light color (the reported bug)
        res = recolor_sprites(str(master), str(self.tmp / "bone2"), target_palette="nes_bone_knight")
        self.assertLess(_L(tuple(int(res["mapping"]["#101834"][i:i + 2], 16) for i in (1, 3, 5))), 0.5)

    def test_explicit_source_palette_unchanged(self) -> None:
        self.assertEqual(auto_color_map("nes_crimson_hero", "nes_cobalt_brick"),
                         auto_color_map("nes_crimson_hero", "nes_cobalt_brick", lightness_order=False))

    def test_shader_lightness_order_matches_png_mapping(self) -> None:
        master = StarterFixture.root() / "assets" / "hero" / "master.png"
        res = recolor_sprites(str(master), str(self.tmp / "o"), target_palette="nes_bone_knight")
        src = sprite_colors([str(master)])
        sh = export_palette_shader(src, {"bone": "nes_bone_knight"}, str(self.tmp / "sh"), lightness_order=True)
        self.assertEqual(sh["mappings"]["bone"], res["mapping"])

    def test_bad_palette_param(self) -> None:
        im = self.tmp / "a.png"
        Image.new("RGBA", (2, 2), (200, 10, 10, 255)).save(im)
        with self.assertRaises(InputError) as cm:
            recolor_sprites(str(im), str(self.tmp / "o"), target_palette="no_such_palette")
        self.assertEqual(cm.exception.extra.get("param"), "target_palette")
        with self.assertRaises(InputError) as cm:
            recolor_sprites(str(im), str(self.tmp / "o"), color_map={"#zzzzzz": "#000000"})
        self.assertEqual(cm.exception.extra.get("param"), "color_map")


# 3 ------------------------------------------------------------------------------------------
class PixelizeDespillTest(_Tmp):
    BODY = (40, 120, 60)

    def _spill(self) -> Path:
        n, s = 32, 8
        a = np.zeros((n, n, 3), np.uint8)
        a[:] = (255, 0, 255)
        fringe = (np.array(self.BODY) + np.array((255, 0, 255))) // 2
        a[7:25, 9:23] = fringe
        a[8:24, 10:22] = self.BODY
        p = self.tmp / "spill.png"
        Image.fromarray(a).resize((n * s, n * s), Image.NEAREST).save(p)
        return p

    def _colors(self, path: Path) -> dict:
        a = np.asarray(Image.open(path).convert("RGBA"))
        op = a[..., 3] >= 128
        u, c = np.unique(a[op][:, :3], axis=0, return_counts=True)
        return {tuple(int(v) for v in k): int(n) for k, n in zip(u, c)}

    def test_corner_key_fringe_despilled_by_default(self) -> None:
        src = self._spill()
        # bg="transparent" keys the corner color out (it was bg="corners" before T1-5 / BC-T1a)
        res = pixelize(str(src), str(self.tmp / "on.png"), size=(32, 32), bg="transparent")
        self.assertTrue(res["despill"])
        off = pixelize(str(src), str(self.tmp / "off.png"), size=(32, 32), bg="transparent", despill=False)
        self.assertFalse(off["despill"])
        fringe = tuple(int(v) for v in (np.array(self.BODY) + np.array((255, 0, 255))) // 2)
        self.assertEqual(self._colors(self.tmp / "off.png").get(fringe), 60)
        # only the 4 diagonal ring corners (no 4-neighbour inside the body) survive, as in gen's despill
        self.assertLessEqual(self._colors(self.tmp / "on.png").get(fringe, 0), 4)

    def test_cli_pixelize_reports_despill(self) -> None:
        code, res = run_cli("pixelize", self._spill(), "--out", self.tmp / "c.png", "--size", "32x32", "--bg", "transparent")
        self.assertEqual(code, 0, res)
        self.assertTrue(res["despill"])


# 4 ------------------------------------------------------------------------------------------
class QualityUsedColorsTest(_Tmp):
    def test_ramp_harmony_ignores_unused_palette_colors(self) -> None:
        root = StarterFixture.root()
        pal = str(root / "palettes" / "nes_master_gothic.gpl")
        hero = Image.open(root / "assets" / "hero" / "master.png")
        with_pal = check_quality(hero, palette=pal)
        without = check_quality(hero)
        # only the colors the hero draws are graded: the palette's other entries change nothing
        for key in ("near_duplicate_pairs", "rare_colors", "orphan_ratio", "jaggy_kinks"):
            self.assertEqual(with_pal["metrics"].get(key), without["metrics"].get(key), key)
        # the palette's declared #ramps group the colors by material, so a blue cloth next to a steel
        # grey of the same lightness is not a "muddy" ramp step (it is, grouped by hue alone)
        self.assertEqual(with_pal["metrics"]["ramp_issues"], 0)
        self.assertTrue(with_pal["pass"], with_pal["issues"])
        # colors outside every declared ramp are still graded among themselves
        flat = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
        for i, c in enumerate([(120, 40, 160), (124, 44, 166), (128, 48, 170)]):  # 3 near-identical purples
            for x in range(8):
                flat.putpixel((x, i * 2 + 1), (*c, 255))
                flat.putpixel((x, i * 2 + 2), (*c, 255))
        graded = check_quality(flat, palette=pal, rules=["ramp_harmony"])
        self.assertGreater(graded["metrics"]["ramp_issues"] + graded["metrics"]["near_duplicate_pairs"], 0)
        # different sprites no longer all get the palette's warnings
        coin = check_quality(Image.open(root / "assets" / "coin" / "master.png"), palette=pal, rules=["ramp_harmony"])
        self.assertEqual(coin["metrics"]["near_duplicate_pairs"], 0)

    def test_unknown_palette_still_rejected(self) -> None:
        with self.assertRaises(InputError):
            check_quality(Image.new("RGBA", (4, 4), (255, 0, 0, 255)), palette="no_such_palette")


# 5 ------------------------------------------------------------------------------------------
class StarterArtLintTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.reports = {t: scaffold_project(Path(cls._tmp.name) / t, t) for t in TEMPLATES}

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_every_master_and_frame_passes_interior_black(self) -> None:
        for t, rep in self.reports.items():
            root = Path(rep["project_root"])
            for png in sorted(root.glob("assets/*/master.png")) + sorted(root.glob("assets/*/frames/*.png")):
                res = lint_image(Image.open(png), palette=rep["palette_path"], check_interior_black=True)
                self.assertTrue(res["pass"], (t, png.relative_to(root).as_posix(), res["errors"]))

    def test_next_lint_and_export_hints_succeed(self) -> None:
        import shlex

        for t, rep in self.reports.items():
            cwd = Path.cwd()
            for cmd in rep["next"]:
                argv = shlex.split(cmd)
                if argv[0] == "cd":  # the hints open with `cd <project>`; later paths are relative to it
                    cwd = Path(argv[1])
                    continue
                if argv[0] != "mode8" or argv[1] not in ("lint", "export"):
                    continue  # godot / studio block, gen needs ComfyUI
                with contextlib.chdir(cwd):
                    code, res = run_cli(*argv[1:])
                self.assertEqual(code, 0, (t, cmd, res))
                self.assertTrue(res.get("pass", True), (t, cmd, res))

    def test_readme_quickstart_lint_and_verify(self) -> None:
        root = Path(self.reports["platformer"]["project_root"])
        code, res = run_cli("lint", root / "assets/hero/master.png", "--palette", "nes_master_gothic", "--quality",
                            "--check-interior-black")
        self.assertEqual(code, 0, res)
        self.assertTrue(res["quality"]["pass"], res["quality"]["issues"])
        code, res = run_cli("verify", "--assets-dir", root / "assets/hero", "--palette", "nes_master_gothic")
        self.assertEqual(code, 0, res)


class CloseInteriorBlackTest(unittest.TestCase):
    def test_notch_closed_with_body_color(self) -> None:
        a = np.zeros((6, 6, 4), np.uint8)
        a[1:5, 1:5] = (10, 200, 10, 255)
        a[2, 2] = (0, 0, 0, 255)  # interior black
        a[0, 0] = (0, 0, 0, 255)  # outline black touching transparency stays
        im, n = close_interior_black(Image.fromarray(a, "RGBA"))
        out = np.asarray(im)
        self.assertEqual(n, 1)
        self.assertEqual(tuple(out[2, 2]), (10, 200, 10, 255))
        self.assertEqual(tuple(out[0, 0]), (0, 0, 0, 255))
        self.assertEqual(lint_image(im, check_interior_black=True)["metrics"]["interior_black_pixels"], 0)


# 6 ------------------------------------------------------------------------------------------
class ImportAssetExistsTest(_Tmp):
    def test_import_onto_existing_asset(self) -> None:
        png = self.tmp / "a.png"
        Image.new("RGBA", (4, 4), (200, 10, 10, 255)).save(png)
        import_to_project(str(png), str(self.tmp / "p"), "hero")
        with self.assertRaises(AssetExistsError) as cm:
            import_to_project(str(png), str(self.tmp / "p"), "hero")
        self.assertIsInstance(cm.exception, FileExistsError)
        err = error_payload(cm.exception)["error"]
        self.assertEqual((err["type"], err["asset"], err["path"]), ("AssetExistsError", "hero", "assets/hero"))
        code, res = run_cli("import", png, "--project-root", self.tmp / "p", "--name", "hero")
        self.assertEqual(code, 2)
        self.assertEqual(res["error"]["type"], "AssetExistsError")


# 7 ------------------------------------------------------------------------------------------
class ErrorParamTest(_Tmp):
    def test_font_color_param(self) -> None:
        code, res = run_cli("font", "--out-dir", self.tmp / "f", "--color", "red")
        self.assertEqual(code, 2)
        self.assertEqual(res["error"]["param"], "color")

    def test_params_named(self) -> None:
        from mode8.font import export_font
        from mode8.fx import generate_fx
        from mode8.maps import generate_lighting_maps
        from mode8.pixelize import pixelize_image
        from mode8.ui import generate_ui

        sprite = self.tmp / "s.png"
        Image.new("RGBA", (8, 8), (200, 10, 10, 255)).save(sprite)
        cases = [
            (lambda: export_font(str(self.tmp / "f"), outline="nope"), "outline"),
            (lambda: export_font(str(self.tmp / "f"), formats=("png", "bmp")), "formats"),
            (lambda: generate_fx("nope", str(self.tmp / "fx")), "kinds"),
            (lambda: generate_ui("nope", str(self.tmp / "ui")), "kinds"),
            (lambda: generate_ui("panel", str(self.tmp / "ui"), style="nope"), "style"),
            (lambda: pixelize_image(Image.open(sprite), metric="nope"), "metric"),
            (lambda: pixelize_image(Image.open(sprite), palette="no_such_palette"), "palette"),
            (lambda: generate_lighting_maps([str(sprite)], str(self.tmp / "m"), emissive_min_chroma=-1),
             "emissive_min_chroma"),
            (lambda: check_quality(Image.open(sprite), rules=["nope"]), "quality_rules"),
            (lambda: export_autotile("grass", str(self.tmp / "at"), layout="nope"), "layout"),
            (lambda: scaffold_project(self.tmp / "s", "nope"), "template"),
        ]
        for fn, param in cases:
            with self.subTest(param=param):
                with self.assertRaises(InputError) as cm:
                    fn()
                self.assertEqual(cm.exception.extra.get("param"), param, str(cm.exception))

    def test_ui_missing_source_is_not_found(self) -> None:
        from mode8.ui import generate_ui

        with self.assertRaises(NotFoundError) as cm:
            generate_ui("panel", str(self.tmp / "ui"), source=str(self.tmp / "missing.png"), margins=(1, 1, 1, 1))
        self.assertEqual(cm.exception.extra.get("param"), "source")


# 8 ------------------------------------------------------------------------------------------
class AutotileManifestTest(_Tmp):
    def test_manifest_identity_and_tsx_tilecount(self) -> None:
        rep = export_autotile("grass", str(self.tmp / "at"), layout="blob47", formats=["tiled"])
        meta = json.loads(Path(rep["sheet"]["json"]).read_text())
        from mode8 import __version__

        self.assertEqual(meta["format_version"], 2)  # BC11/BC13: view, style, collision, palette name
        self.assertEqual(meta["mode8_version"], __version__)
        self.assertEqual((meta["app"], meta["version"]), ("mode8", __version__))  # legacy keys kept
        # The sheet holds a full 8x6 grid (47 tiles + 1 empty cell); Tiled's tilecount counts grid cells.
        tsx = Path(rep["tiled"]["tsx"]).read_text()
        w, h = Image.open(rep["sheet"]["image"]).size
        cells = (w // meta["tile_size"][0]) * (h // meta["tile_size"][1])
        self.assertIn(f'tilecount="{cells}"', tsx)
        self.assertEqual(meta["tile_count"], 47)


# 9 ------------------------------------------------------------------------------------------
class LayeredRoundTripNamesTest(_Tmp):
    def test_layered_frame_name_survives_import(self) -> None:
        a = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
        a.paste((200, 30, 30, 255), (2, 2, 6, 6))
        b = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
        b.paste((30, 30, 200, 255), (3, 3, 5, 5))
        ase = self.tmp / "x.aseprite"
        rep = write_aseprite_layers(str(ase), [{"id": "base", "name": "Base"}, {"id": "ink", "name": "Ink"}],
                                    {"base": a, "ink": b})
        self.assertEqual(rep["frames"], [LAYERED_FRAME_NAME])
        res = import_to_project(str(ase), str(self.tmp / "p"), "hero", layers="keep")
        self.assertEqual(res["frames"], rep["frames"])
        # ids keep the 1.0.0 scheme (layer-name based, case kept)
        self.assertEqual([l["id"] for l in Mode8Project(self.tmp / "p").get_layers("hero")], ["Base", "Ink"])

    def test_layer_ids_unique_case_insensitively(self) -> None:
        used: set[str] = set()
        ids = [_layer_id(n, used, i) for i, n in enumerate(["Base", "base", "BASE"])]
        self.assertEqual(ids, ["Base", "base_2", "BASE_3"])
        self.assertEqual(len({i.lower() for i in ids}), 3)


if __name__ == "__main__":
    unittest.main()
