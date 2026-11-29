"""MCP surface for the v0.8.0 features: layer tools, save_master on_layers, quality options,
sheet_cols, emissive presets/thresholds and import layers.

Tools are exercised through `mcp_server.call_tool_sync` (SDK-independent), so these tests run with or
without the optional MCP SDK. No GPU, ComfyUI or network.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from mode8 import mcp_server
from mode8.aseprite import write_aseprite_layers
from mode8.project import Mode8Project, flatten_layers, init_project

REPO_ROOT = Path(__file__).resolve().parent.parent
HERO_PAL = str(REPO_ROOT / "artkit" / "palettes" / "nes_crimson_hero.gpl")

RED = (200, 40, 40, 255)
BLUE = (40, 60, 210, 255)
GREEN = (40, 160, 60, 255)
CLEAR = (0, 0, 0, 0)


def _solid(size, color, box=None) -> Image.Image:
    a = np.zeros((size[1], size[0], 4), dtype=np.uint8)
    x0, y0, x1, y1 = box or (0, 0, size[0], size[1])
    a[y0:y1, x0:x1] = color
    return Image.fromarray(a, "RGBA")


def _arr(im_or_path) -> np.ndarray:
    if isinstance(im_or_path, Image.Image):
        return np.asarray(im_or_path.convert("RGBA"))
    with Image.open(im_or_path) as im:
        return np.asarray(im.convert("RGBA"))


def call(name: str, args: dict, expect_error: bool = False) -> tuple[dict, list]:
    report, previews, is_error = mcp_server.call_tool_sync(name, args)
    if is_error != expect_error:
        raise AssertionError(f"{name}: is_error={is_error}, report={report}")
    return report, previews


def _preview_images(previews) -> list[Image.Image]:
    out = []
    for src, zoom in previews:
        data, _ = mcp_server.encode_png_preview(src, zoom)
        import base64
        import io

        out.append(Image.open(io.BytesIO(base64.b64decode(data))))
    return out


class _ProjectTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.root = self.dir / "proj"
        init_project(str(self.root), name="t", default_size=(8, 8))
        self.project = Mode8Project(self.root)
        self.project.create_asset("hero", master=_solid((8, 8), RED, (1, 1, 7, 7)), actor="human")
        self.base = {"project_root": str(self.root), "asset": "hero"}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def png(self, name: str, im: Image.Image) -> str:
        path = self.dir / f"{name}.png"
        im.save(path)
        return str(path)

    def master(self) -> np.ndarray:
        return _arr(self.project.asset_dir("hero") / "master.png")

    def layer_px(self, layer_id: str) -> np.ndarray:
        stack = self.project.get_layers("hero")
        row = next(l for l in stack if l["id"] == layer_id)
        return _arr(self.project.asset_dir("hero") / "layers" / row["file"])

    def assert_master_invariant(self) -> None:
        stack = self.project.get_layers("hero")
        if stack is None:
            return
        images = {l["id"]: Image.fromarray(self.layer_px(l["id"]), "RGBA") for l in stack}
        np.testing.assert_array_equal(self.master(), _arr(flatten_layers(stack, images)))

    def ids(self) -> list[str] | None:
        stack = self.project.get_layers("hero")
        return None if stack is None else [l["id"] for l in stack]


class ProjectLayersToolTest(_ProjectTest):
    def test_flat_and_layered_reports_with_previews(self) -> None:
        report, previews = call("mode8_project_layers", self.base)
        self.assertTrue(report["ok"])
        self.assertFalse(report["layered"])
        self.assertIsNone(report["layers"])
        self.assertEqual(report["layer_count"], 0)
        self.assertEqual(len(previews), 1)  # master only
        call("mode8_project_edit_layers", {**self.base, "action": "init"})
        call("mode8_project_save_layer", {**self.base, "image_path": self.png("g", _solid((8, 8), GREEN, (0, 6, 8, 8))),
                                          "name": "Ground", "visible": False})
        report, previews = call("mode8_project_layers", self.base)
        self.assertTrue(report["layered"])
        self.assertEqual(report["layer_count"], 2)
        self.assertEqual([l["id"] for l in report["layers"]], ["base", "layer-1"])
        self.assertEqual(report["layers"][1]["name"], "Ground")
        self.assertEqual(len(report["layers"][0]["sha256"]), 64)
        self.assertEqual(report["master_sha256"], self.project.get_asset("hero")["master_sha256"])
        self.assertEqual(len(previews), 2)  # flattened master + per-layer contact sheet
        self.assertIsInstance(previews[1][0], Image.Image)
        master_img, sheet = _preview_images(previews)
        self.assertEqual(master_img.size[0] % 8, 0)
        self.assertGreater(sheet.width, sheet.height)  # two cells side by side
        self.assertIn("mode8_project_layers", mcp_server._THREADED_TOOLS)


class SaveLayerToolTest(_ProjectTest):
    def test_new_layer_positions_and_props(self) -> None:
        blue = self.png("b", _solid((8, 8), BLUE, (2, 2, 6, 6)))
        report, previews = call("mode8_project_save_layer", {**self.base, "image_path": blue, "name": "Glow",
                                                             "opacity": 128})
        self.assertTrue(report["created"])
        self.assertEqual(self.ids(), ["base", "layer-1"])  # flat asset promoted in the same entry
        self.assertEqual(report["layer_id"], "layer-1")
        self.assertEqual(report["layers"][1]["opacity"], 128)
        self.assertEqual(report["entries"], [report["entry_id"]])
        self.assertEqual(report["pinned_preserved"], 0)
        self.assertEqual(len(previews), 2)
        entry = self.project.history("hero", limit=1)[-1]
        self.assertEqual((entry["actor"], entry["op"]), ("agent", "layer_add"))
        self.assert_master_invariant()
        call("mode8_project_save_layer", {**self.base, "image_path": blue, "position": "bottom"})
        self.assertEqual(self.ids(), ["layer-2", "base", "layer-1"])
        call("mode8_project_save_layer", {**self.base, "image_path": blue, "position": "above:base"})
        self.assertEqual(self.ids(), ["layer-2", "base", "layer-3", "layer-1"])
        call("mode8_project_save_layer", {**self.base, "image_path": blue, "position": "below:layer-1"})
        self.assertEqual(self.ids(), ["layer-2", "base", "layer-3", "layer-4", "layer-1"])
        self.assert_master_invariant()
        for bad in ("middle", "above:nope", "above:"):
            err, _ = call("mode8_project_save_layer", {**self.base, "image_path": blue, "position": bad},
                          expect_error=True)
            self.assertEqual(err["error"]["type"], "InputError", bad)
        err, _ = call("mode8_project_save_layer", {**self.base, "image_path": blue,
                                                   "expected_layer_sha256": "0" * 64}, expect_error=True)
        self.assertIn("layer", err["error"]["msg"])
        err, _ = call("mode8_project_save_layer", {**self.base, "image_path": self.png("big", _solid((9, 8), RED))},
                      expect_error=True)
        self.assertIn("canvas", err["error"]["msg"])
        err, _ = call("mode8_project_save_layer", {**self.base, "image_path": str(self.dir / "missing.png")},
                      expect_error=True)
        self.assertEqual(err["error"]["type"], "NotFoundError")

    def test_existing_layer_pixels_and_props(self) -> None:
        call("mode8_project_edit_layers", {**self.base, "action": "init"})
        green = self.png("g", _solid((8, 8), GREEN, (0, 0, 8, 3)))
        before = self.project.get_asset("hero")["master_sha256"]
        report, _ = call("mode8_project_save_layer", {**self.base, "image_path": green, "layer_id": "base"})
        self.assertFalse(report["created"])
        self.assertEqual(report["previous_sha256"], before)
        np.testing.assert_array_equal(self.layer_px("base"), _arr(green))
        self.assertEqual(len(report["entries"]), 1)
        self.assertEqual(self.project.history("hero", limit=1)[-1]["op"], "layer_edit")
        before = report["sha256"]
        report, _ = call("mode8_project_save_layer", {**self.base, "image_path": green, "layer_id": "base",
                                                      "name": "Paint", "opacity": 200, "visible": True,
                                                      "expected_sha256": before,
                                                      "expected_layer_sha256": report["layer_sha256"]})
        self.assertEqual(len(report["entries"]), 2)
        self.assertEqual(report["previous_sha256"], before)
        self.assertEqual((report["layers"][0]["name"], report["layers"][0]["opacity"]), ("Paint", 200))
        self.assert_master_invariant()
        err, _ = call("mode8_project_save_layer", {**self.base, "image_path": green, "layer_id": "nope"},
                      expect_error=True)
        self.assertIn("nope", err["error"]["msg"])
        call("mode8_project_edit_layers", {**self.base, "action": "flatten"})
        err, _ = call("mode8_project_save_layer", {**self.base, "image_path": green, "layer_id": "base"},
                      expect_error=True)
        self.assertIn("no layers", err["error"]["msg"])

    def test_respect_pins_preserves_pinned_coords(self) -> None:
        # A human edit pins the 2x2 block at (1..2, 1..2) (where it changed the master).
        human = self.master().copy()
        human[1:3, 1:3] = BLUE
        self.project.save_master("hero", Image.fromarray(human, "RGBA"), actor="human", op="studio_edit",
                                 update_pins=True)
        pins = _arr(self.project.asset_dir("hero") / "pins.png")[..., 3] >= 128
        self.assertEqual(int(pins.sum()), 4)
        call("mode8_project_edit_layers", {**self.base, "action": "init"})

        # New layer: pinned coords stay transparent (the layer's "previous" pixels).
        paint = self.png("paint", _solid((8, 8), GREEN))
        report, _ = call("mode8_project_save_layer", {**self.base, "image_path": paint, "layer_id": None})
        self.assertEqual((report["pinned_pixels"], report["pinned_preserved"]), (4, 4))
        new = self.layer_px(report["layer_id"])
        self.assertTrue((new[pins] == CLEAR).all())
        self.assertTrue((new[~pins] == GREEN).all())
        self.assert_master_invariant()
        np.testing.assert_array_equal(self.master()[pins], human[pins])  # pinned pixels still read the same

        # Existing layer: pinned coords keep that layer's previous pixels.
        report, _ = call("mode8_project_save_layer", {**self.base, "image_path": paint, "layer_id": "base"})
        self.assertEqual(report["pinned_preserved"], 4)
        base = self.layer_px("base")
        np.testing.assert_array_equal(base[pins], human[pins])
        self.assertTrue((base[~pins] == GREEN).all())
        # Untouched pinned pixels are not counted.
        report, _ = call("mode8_project_save_layer", {**self.base, "image_path": self.png("same", Image.fromarray(base)),
                                                      "layer_id": "base"})
        self.assertEqual(report["pinned_preserved"], 0)

        # respect_pins=False overwrites pinned pixels.
        report, _ = call("mode8_project_save_layer", {**self.base, "image_path": paint, "layer_id": "base",
                                                      "respect_pins": False})
        self.assertEqual((report["pinned_pixels"], report["pinned_preserved"]), (0, 0))
        self.assertTrue((self.layer_px("base") == GREEN).all())

    def test_stale_hashes_conflict_and_write_nothing(self) -> None:
        call("mode8_project_edit_layers", {**self.base, "action": "init"})
        paint = self.png("paint", _solid((8, 8), GREEN))
        before_master = self.master().copy()
        before_ids = self.ids()
        for extra in ({"expected_sha256": "0" * 64}, {"expected_sha256": "0" * 64, "layer_id": "base"},
                      {"layer_id": "base", "expected_layer_sha256": "f" * 64}):
            err, previews = call("mode8_project_save_layer", {**self.base, "image_path": paint, **extra},
                                 expect_error=True)
            self.assertEqual(err["error"]["type"], "ConflictError", extra)
            self.assertIn("expected_sha256", err["error"])
            self.assertIn("actual_sha256", err["error"])
            self.assertEqual(previews, [])
        np.testing.assert_array_equal(self.master(), before_master)
        self.assertEqual(self.ids(), before_ids)


class EditLayersToolTest(_ProjectTest):
    def test_all_actions(self) -> None:
        report, previews = call("mode8_project_edit_layers", {**self.base, "action": "init", "name": "Ink"})
        self.assertEqual((report["action"], self.ids()), ("init", ["base"]))
        self.assertEqual(report["layers"][0]["name"], "Ink")
        self.assertEqual(len(previews), 2)
        err, _ = call("mode8_project_edit_layers", {**self.base, "action": "init"}, expect_error=True)
        self.assertIn("already", err["error"]["msg"])

        call("mode8_project_save_layer", {**self.base, "image_path": self.png("b", _solid((8, 8), BLUE, (0, 0, 4, 4)))})
        report, _ = call("mode8_project_edit_layers", {**self.base, "action": "set", "layer_id": "layer-1",
                                                       "visible": False, "opacity": 90, "name": "Blue"})
        row = report["layers"][1]
        self.assertEqual((row["visible"], row["opacity"], row["name"]), (False, 90, "Blue"))
        self.assert_master_invariant()

        report, _ = call("mode8_project_edit_layers", {**self.base, "action": "duplicate", "layer_id": "layer-1"})
        self.assertEqual(self.ids(), ["base", "layer-1", "layer-1-copy"])
        self.assertEqual(report["layer_id"], "layer-1-copy")

        report, _ = call("mode8_project_edit_layers", {**self.base, "action": "reorder",
                                                       "order": ["layer-1-copy", "base", "layer-1"]})
        self.assertEqual(self.ids(), ["layer-1-copy", "base", "layer-1"])
        call("mode8_project_edit_layers", {**self.base, "action": "reorder", "order": "base,layer-1,layer-1-copy"})
        self.assertEqual(self.ids(), ["base", "layer-1", "layer-1-copy"])
        self.assert_master_invariant()

        call("mode8_project_edit_layers", {**self.base, "action": "set", "layer_id": "layer-1", "visible": True})
        rendered = self.master().copy()
        report, _ = call("mode8_project_edit_layers", {**self.base, "action": "merge_down", "layer_id": "layer-1"})
        self.assertEqual(self.ids(), ["base", "layer-1-copy"])
        self.assertEqual(report["merged"], "layer-1")
        np.testing.assert_array_equal(self.master(), rendered)
        self.assert_master_invariant()

        report, _ = call("mode8_project_edit_layers", {**self.base, "action": "delete", "layer_id": "layer-1-copy"})
        self.assertEqual(self.ids(), ["base"])

        report, previews = call("mode8_project_edit_layers", {**self.base, "action": "flatten"})
        self.assertIsNone(report["layers"])
        self.assertFalse(report["layered"])
        self.assertEqual(report["layers_dropped"], 1)
        self.assertEqual(len(previews), 1)
        self.assertIsNone(self.ids())
        self.assertTrue(report["can_undo"])

        ops = [e["op"] for e in self.project.history("hero", limit=50)]
        for op in ("layers_init", "layer_props", "layer_duplicate", "layer_reorder", "layer_merge", "layer_delete",
                   "layers_flatten"):
            self.assertIn(op, ops)
        self.assertTrue(all(e["actor"] == "agent" for e in self.project.history("hero", limit=50)
                            if e["op"].startswith("layer")))

    def test_conflict_and_argument_errors(self) -> None:
        call("mode8_project_edit_layers", {**self.base, "action": "init"})
        err, _ = call("mode8_project_edit_layers", {**self.base, "action": "flatten", "expected_sha256": "0" * 64},
                      expect_error=True)
        self.assertEqual(err["error"]["type"], "ConflictError")
        self.assertEqual(err["error"]["expected_sha256"], "0" * 64)
        self.assertEqual(err["error"]["actual_sha256"], self.project.get_asset("hero")["master_sha256"])
        self.assertEqual(self.ids(), ["base"])
        for args in ({"action": "explode"}, {"action": "set"}, {"action": "delete"}, {"action": "reorder"},
                     {"action": "merge_down", "layer_id": "base"}, {"action": "delete", "layer_id": "base"}):
            err, _ = call("mode8_project_edit_layers", {**self.base, **args}, expect_error=True)
            self.assertEqual(err["error"]["type"], "InputError", args)
        sha = self.project.get_asset("hero")["master_sha256"]
        report, _ = call("mode8_project_edit_layers", {**self.base, "action": "flatten", "expected_sha256": sha})
        self.assertEqual(report["previous_sha256"], sha)


class SaveMasterOnLayersTest(_ProjectTest):
    def test_error_then_flatten(self) -> None:
        call("mode8_project_edit_layers", {**self.base, "action": "init"})
        call("mode8_project_save_layer", {**self.base, "image_path": self.png("g", _solid((8, 8), GREEN, (0, 0, 2, 2)))})
        new = self.png("new", _solid((8, 8), BLUE, (1, 1, 7, 7)))
        err, _ = call("mode8_project_save_master", {**self.base, "image_path": new}, expect_error=True)
        e = err["error"]
        self.assertEqual(e["type"], "LayeredAssetError")
        self.assertEqual((e["layered"], e["layer_count"], e["asset"]), (True, 2, "hero"))
        self.assertIn("on_layers='flatten'", e["hint"])
        self.assertIn("mode8_project_save_layer", e["hint"])
        self.assertEqual(self.ids(), ["base", "layer-1"])
        err, _ = call("mode8_project_save_master", {**self.base, "image_path": new, "on_layers": "merge"},
                      expect_error=True)
        self.assertEqual(err["error"]["type"], "InputError")

        report, _ = call("mode8_project_save_master", {**self.base, "image_path": new, "on_layers": "flatten"})
        self.assertEqual(report["layers_dropped"], 2)
        self.assertIsNone(self.ids())
        np.testing.assert_array_equal(self.master(), _arr(new))
        self.project.undo("hero", actor="human")  # one undo restores master + every layer
        self.assertEqual(self.ids(), ["base", "layer-1"])
        self.assert_master_invariant()
        props = mcp_server._tool_specs()["mode8_project_save_master"]["schema"]["properties"]
        self.assertEqual(props["on_layers"]["enum"], ["error", "flatten"])


def _noisy_sprite() -> Image.Image:
    a = np.zeros((16, 16, 4), dtype=np.uint8)
    a[1:15, 1:15] = (0, 0, 0, 255)
    a[2:14, 2:14] = (200, 40, 40, 255)
    for x, y in ((4, 4), (8, 5), (11, 9), (5, 11), (9, 12)):
        a[y, x] = (40, 60, 210, 255)
    return Image.fromarray(a, "RGBA")


class QualityAndSheetToolsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_lint_quality(self) -> None:
        sprite = self.dir / "noisy.png"
        _noisy_sprite().save(sprite)
        report, _ = call("mode8_lint", {"sprite": str(sprite)})
        self.assertNotIn("quality", report)
        report, _ = call("mode8_lint", {"sprite": str(sprite), "quality": True})
        self.assertTrue(report["pass"])  # advisory only
        self.assertFalse(report["quality"]["pass"])
        self.assertIn("orphan_pixels", [i["rule"] for i in report["quality"]["issues"]])
        report, _ = call("mode8_lint", {"sprite": str(sprite), "quality": True, "quality_rules": ["jaggies"]})
        self.assertEqual(report["quality"]["rules"], ["jaggies"])
        self.assertTrue(report["quality"]["pass"])
        report, _ = call("mode8_lint", {"sprite": str(sprite), "quality_rules": "orphan_pixels,ramp_harmony"})
        self.assertEqual(report["quality"]["rules"], ["orphan_pixels", "ramp_harmony"])
        err, _ = call("mode8_lint", {"sprite": str(sprite), "quality": True, "quality_rules": ["bogus"]},
                      expect_error=True)
        self.assertIn("bogus", err["error"]["msg"])

    def test_verify_quality(self) -> None:
        assets = self.dir / "assets"
        assets.mkdir()
        _noisy_sprite().save(assets / "noisy.png")
        report, _ = call("mode8_verify", {"assets_dir": str(assets)})
        self.assertNotIn("quality_summary", report)
        report, _ = call("mode8_verify", {"assets_dir": str(assets), "quality": True})
        self.assertTrue(report["pass"])
        self.assertEqual(report["quality_summary"]["sprites_with_warnings"], 1)
        self.assertGreaterEqual(report["quality_summary"]["total_warnings"], 1)
        self.assertFalse(report["quality_pass"])
        report, _ = call("mode8_verify", {"assets_dir": str(assets), "quality": True, "quality_rules": "jaggies"})
        self.assertEqual(report["quality_summary"]["sprites_with_warnings"], 0)

    def test_fx_and_anim_sheet_cols(self) -> None:
        sizes = {}
        for cols in (2, 12):
            sheet = self.dir / f"fx_{cols}.png"
            call("mode8_fx", {"kinds": "sparkle", "out_dir": str(self.dir / f"fx{cols}"), "frame_count": 6,
                              "sheet": str(sheet), "sheet_cols": cols})
            with Image.open(sheet) as im:
                sizes[cols] = im.size
        self.assertLess(sizes[2][0], sizes[12][0])
        err, _ = call("mode8_fx", {"kinds": "sparkle", "out_dir": str(self.dir / "fx0"), "sheet_cols": 0},
                      expect_error=True)
        self.assertIn("sheet_cols", err["error"]["msg"])

        master = self.dir / "hero.png"
        call("mode8_draft", {"archetype": "knight_right", "out": str(master), "palette": HERO_PAL})
        sizes = {}
        for cols in (3, 12):
            sheet = self.dir / f"anim_{cols}.png"
            report, previews = call("mode8_anim", {"master": str(master), "out_dir": str(self.dir / f"a{cols}"),
                                                   "rig": "humanoid", "sheet": str(sheet), "sheet_cols": cols})
            self.assertEqual(report["sheet"], str(sheet))
            self.assertEqual(previews, [(str(sheet), 1)])
            with Image.open(sheet) as im:
                sizes[cols] = im.size
        self.assertLess(sizes[3][0], sizes[12][0])
        # The default sheet is pixel-identical to what animate_sprite itself draws.
        from mode8.anim import animate_sprite

        own = self.dir / "own.png"
        animate_sprite(str(master), "humanoid", str(self.dir / "own"), sheet_path=str(own))
        np.testing.assert_array_equal(_arr(own), _arr(self.dir / "anim_12.png"))
        for name in ("mode8_fx", "mode8_anim"):
            prop = mcp_server._tool_specs()[name]["schema"]["properties"]["sheet_cols"]
            self.assertEqual((prop["default"], prop["minimum"]), (12, 1))

    def test_old_backends_reject_non_default_new_options(self) -> None:
        def old_fx(kinds, out_dir, source=None, palette=None, frame_count=6, size=None, seed=0, prefix=None,
                   sheet=None):
            return {"files": []}

        with mock.patch("mode8.fx.generate_fx", old_fx):
            call("mode8_fx", {"kinds": "sparkle", "out_dir": str(self.dir)})
            err, _ = call("mode8_fx", {"kinds": "sparkle", "out_dir": str(self.dir), "sheet_cols": 4},
                          expect_error=True)
            self.assertIn("sheet_cols", err["error"]["msg"])


class EmissiveAndImportToolsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_emissive_schema_documents_presets_and_gate(self) -> None:
        desc = mcp_server._EMISSIVE["description"]
        for word in ("'auto'", "'neon'", "'flame'", "'none'", "#rrggbb", "comma-separated"):
            self.assertIn(word, desc)
        specs = mcp_server._tool_specs()
        for name in ("mode8_maps", "mode8_export"):
            props = specs[name]["schema"]["properties"]
            self.assertEqual(props["emissive"]["description"], desc)
            self.assertEqual(props["emissive_min_chroma"]["default"], 0.13)
            self.assertEqual(props["emissive_min_lightness"]["default"], 0.58)
            self.assertIn("emissive_exclude", props)

    def test_maps_and_export_forward_emission_gate(self) -> None:
        a = np.zeros((10, 10, 4), dtype=np.uint8)
        a[1:9, 1:9] = (60, 120, 50, 255)
        a[2:4, 2:4] = (57, 255, 20, 255)
        a[6:8, 6:8] = (255, 150, 30, 255)
        sprite = self.dir / "s.png"
        Image.fromarray(a, "RGBA").save(sprite)
        report, _ = call("mode8_maps", {"inputs": str(sprite), "out_dir": str(self.dir / "m1")})
        self.assertGreater(report["emissive_pixels"], 0)
        self.assertEqual((report["emissive_min_chroma"], report["emissive_min_lightness"]), (0.13, 0.58))
        report, _ = call("mode8_maps", {"inputs": str(sprite), "out_dir": str(self.dir / "m2"), "emissive": "none"})
        self.assertEqual(report["emissive_pixels"], 0)
        report, _ = call("mode8_maps", {"inputs": str(sprite), "out_dir": str(self.dir / "m3"),
                                        "emissive": "flame", "emissive_exclude": ["#ff961e"]})
        self.assertEqual((report["emissive_pixels"], report["emissive_exclude"]), (0, ["#ff961e"]))
        report, _ = call("mode8_maps", {"inputs": str(sprite), "out_dir": str(self.dir / "m4"),
                                        "emissive_min_lightness": 1.0, "emissive_min_chroma": 0.5})
        self.assertEqual((report["emissive_pixels"], report["emissive_min_lightness"], report["emissive_min_chroma"]), (0, 1.0, 0.5))
        report, _ = call("mode8_export", {"inputs": str(sprite), "out_dir": str(self.dir / "e"), "name": "s",
                                          "formats": "atlas,emission", "emissive": "neon,#ff961e",
                                          "emissive_exclude": "#39ff14", "emissive_min_chroma": 0.2})
        self.assertEqual((report["maps"]["emissive_exclude"], report["maps"]["emissive_min_chroma"]), (["#39ff14"], 0.2))
        self.assertGreater(report["maps"]["emissive_pixels"], 0)  # the explicit flame color still glows

    def test_import_layers(self) -> None:
        src = self.dir / "doc.aseprite"
        stack = [{"id": "a", "name": "Body", "visible": True, "opacity": 255},
                 {"id": "b", "name": "Shade", "visible": False, "opacity": 100}]
        write_aseprite_layers(str(src), stack, {"a": _solid((6, 6), RED, (1, 1, 5, 5)),
                                                "b": _solid((6, 6), BLUE, (1, 3, 5, 5))})
        root = self.dir / "proj"
        call("mode8_import", {"source": str(src), "project_root": str(root), "name": "kept", "layers": "keep"})
        kept = Mode8Project(root).get_layers("kept")
        self.assertEqual([(l["name"], l["visible"], l["opacity"]) for l in kept],
                         [("Body", True, 255), ("Shade", False, 100)])
        call("mode8_import", {"source": str(src), "project_root": str(root), "name": "flat"})
        self.assertIsNone(Mode8Project(root).get_layers("flat"))
        err, _ = call("mode8_import", {"source": str(src), "project_root": str(root), "name": "x", "layers": "both"},
                      expect_error=True)
        self.assertEqual(err["ok"], False)
        report, _ = call("mode8_project_layers", {"project_root": str(root), "asset": "kept"})
        self.assertEqual(report["layer_count"], 2)


if __name__ == "__main__":
    unittest.main()
