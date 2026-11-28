"""v0.8 multi-layer Aseprite read/write and layer-preserving project import."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from mode8.aseprite import _over, read_aseprite, write_aseprite, write_aseprite_layers
from mode8.importer import import_to_project
from mode8.project import Mode8Project, flatten_layers, init_project


def _canon(im: Image.Image) -> np.ndarray:
    a = np.array(im.convert("RGBA"))
    a[a[..., 3] == 0] = 0
    return a


def _same(a: Image.Image, b: Image.Image) -> bool:
    return a.size == b.size and np.array_equal(_canon(a), _canon(b))


_COLORS = np.array([(30, 20, 40), (200, 60, 50), (60, 180, 90), (40, 90, 210), (240, 220, 120), (250, 250, 250),
                    (120, 70, 30), (170, 40, 160)], dtype=np.uint8)


def _sprite(rng: np.random.Generator, w: int = 12, h: int = 10, alpha: tuple[int, ...] = (0, 255)) -> Image.Image:
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[..., :3] = _COLORS[rng.integers(0, len(_COLORS), (h, w))]
    arr[..., 3] = rng.choice(np.array(alpha, dtype=np.uint8), (h, w))
    arr[arr[..., 3] == 0] = 0
    return Image.fromarray(arr, "RGBA")


def _stack_fixture(rng: np.random.Generator) -> tuple[list[dict], dict[str, Image.Image]]:
    stack = [
        {"id": "base", "name": "Base body", "visible": True, "opacity": 255},
        {"id": "shade", "name": "shade", "visible": True, "opacity": 128},
        {"id": "sketch", "name": "sketch (hidden)", "visible": False, "opacity": 255},
        {"id": "glow", "name": "glow", "visible": True, "opacity": 200},
    ]
    images = {
        "base": _sprite(rng),
        "shade": _sprite(rng, alpha=(0, 255, 90)),
        "sketch": _sprite(rng),
        "glow": _sprite(rng, alpha=(0, 0, 60, 180, 255)),
    }
    return stack, images


class OverMatchesPillowTests(unittest.TestCase):
    def test_over_is_bit_exact_with_alpha_composite(self) -> None:
        rng = np.random.default_rng(3)
        for _ in range(10):
            dst = rng.integers(0, 256, (16, 16, 4), dtype=np.uint8)
            src = rng.integers(0, 256, (16, 16, 4), dtype=np.uint8)
            dst[rng.random((16, 16)) < 0.3, 3] = 0
            src[rng.random((16, 16)) < 0.3, 3] = 255
            src[rng.random((16, 16)) < 0.2, 3] = 0
            got = dst.copy()
            _over(got, src, 255)
            want = np.asarray(Image.alpha_composite(Image.fromarray(dst), Image.fromarray(src)))
            np.testing.assert_array_equal(got, want)


class WriteAsepriteLayersTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.rng = np.random.default_rng(8)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_round_trip_names_order_flags_opacity_pixels(self) -> None:
        stack, images = _stack_fixture(self.rng)
        path = self.dir / "stack.aseprite"
        rep = write_aseprite_layers(str(path), stack, images)
        self.assertEqual(rep["frame_count"], 1)
        self.assertEqual(rep["layers"], [s["name"] for s in stack])
        self.assertEqual(rep["layer_ids"], [s["id"] for s in stack])
        self.assertEqual(rep["tags"], [])
        with open(path, "rb") as fh:
            head = fh.read(128)
        self.assertEqual(int.from_bytes(head[14:18], "little") & 1, 1)  # layer opacity is valid

        doc = read_aseprite(str(path))
        self.assertEqual(doc["size"], [12, 10])
        layers = doc["layers"]
        self.assertEqual([layer["name"] for layer in layers], [s["name"] for s in stack])
        self.assertEqual([layer["index"] for layer in layers], [0, 1, 2, 3])
        self.assertEqual([layer["visible"] for layer in layers], [s["visible"] for s in stack])
        self.assertEqual([layer["opacity"] for layer in layers], [s["opacity"] for s in stack])
        for layer in layers:
            self.assertEqual(layer["blend_mode"], 0)
            self.assertEqual(layer["layer_type"], 0)
            self.assertEqual(layer["child_level"], 0)
        frame = doc["frames"][0]
        for layer, spec in zip(layers, stack):
            key = layer["image_key"]
            self.assertTrue(_same(frame["layer_images"][key], images[spec["id"]]), spec["id"])
            self.assertEqual(frame["cel_opacity"][key], 255)
        self.assertEqual(doc["warnings"], [])

    def test_read_composite_matches_flatten_layers(self) -> None:
        stack, images = _stack_fixture(self.rng)
        path = self.dir / "flat.aseprite"
        write_aseprite_layers(str(path), stack, images)
        doc = read_aseprite(str(path))
        np.testing.assert_array_equal(_canon(doc["frames"][0]["image"]), _canon(flatten_layers(stack, images)))

    def test_images_by_file_stem_and_validation(self) -> None:
        im = _sprite(self.rng)
        path = self.dir / "file.aseprite"
        write_aseprite_layers(str(path), [{"id": "a", "name": "A", "file": "paint.png"}], {"paint": im})
        doc = read_aseprite(str(path))
        self.assertTrue(_same(doc["frames"][0]["layer_images"]["A"], im))
        with self.assertRaises(ValueError):
            write_aseprite_layers(str(path), [], {})
        with self.assertRaises(ValueError):
            write_aseprite_layers(str(path), [{"id": "missing"}], {})
        with self.assertRaises(ValueError):
            write_aseprite_layers(str(path), [{"id": "a", "opacity": 300}], {"a": im})
        with self.assertRaises(ValueError):
            write_aseprite_layers(str(path), [{"id": "a"}, {"id": "b"}], {"a": im, "b": _sprite(self.rng, 4, 4)})

    def test_empty_layer_is_kept(self) -> None:
        im = _sprite(self.rng)
        blank = Image.new("RGBA", im.size, (0, 0, 0, 0))
        path = self.dir / "blank.aseprite"
        write_aseprite_layers(str(path), [{"id": "a"}, {"id": "b", "name": "empty"}], {"a": im, "b": blank})
        doc = read_aseprite(str(path))
        self.assertEqual([layer["name"] for layer in doc["layers"]], ["a", "empty"])
        self.assertIsNone(doc["frames"][0]["layer_images"]["empty"].getbbox())
        self.assertNotIn("empty", doc["frames"][0]["cel_opacity"])

    def test_dict_layers_and_base_layer_in_write_aseprite(self) -> None:
        base = {"walk_0": _sprite(self.rng), "walk_1": _sprite(self.rng)}
        fx = {"walk_1": _sprite(self.rng)}
        path = self.dir / "dict.aseprite"
        rep = write_aseprite(
            str(path),
            base,
            layers=[{"name": "fx", "frames": fx, "visible": False, "opacity": 77, "blend_mode": 4}],
            base_layer={"name": "body", "opacity": 190},
        )
        self.assertEqual(rep["layers"], ["body", "fx"])
        doc = read_aseprite(str(path))
        self.assertEqual([(layer["name"], layer["visible"], layer["opacity"], layer["blend_mode"]) for layer in doc["layers"]],
                         [("body", True, 190, 0), ("fx", False, 77, 4)])
        self.assertTrue(any("blend mode 4" in w for w in doc["warnings"]))
        # hidden fx layer: composite is only the base at 190 opacity
        want = flatten_layers([{"id": "b", "opacity": 190}], {"b": base["walk_1"]})
        np.testing.assert_array_equal(_canon(doc["frames"][1]["image"]), _canon(want))
        self.assertTrue(_same(doc["frames"][1]["layer_images"]["fx"], fx["walk_1"]))
        with self.assertRaises(ValueError):
            write_aseprite(str(path), base, layers=[{"name": "x", "frames": fx, "opacity": -1}])
        with self.assertRaises(ValueError):
            write_aseprite(str(path), base, base_layer={"nme": "typo"})

    def test_legacy_tuple_layers_unchanged(self) -> None:
        base = {f"walk_{i}": _sprite(self.rng, 8, 8) for i in range(2)}
        over_arr = np.zeros((8, 8, 4), dtype=np.uint8)
        over_arr[2:5, 3:6] = (250, 250, 10, 255)
        overlay = Image.fromarray(over_arr)
        tuple_path, dict_path = self.dir / "tuple.aseprite", self.dir / "dict.aseprite"
        rep_t = write_aseprite(str(tuple_path), base, layers=[("fx", {"walk_1": overlay})])
        rep_d = write_aseprite(str(dict_path), base, layers=[{"name": "fx", "frames": {"walk_1": overlay}}])
        self.assertEqual(rep_t["layers"], ["sprite", "fx"])
        self.assertEqual(tuple_path.read_bytes(), dict_path.read_bytes())
        self.assertEqual({k: v for k, v in rep_t.items() if k != "out"}, {k: v for k, v in rep_d.items() if k != "out"})
        doc = read_aseprite(str(tuple_path))
        self.assertEqual([(layer["visible"], layer["opacity"]) for layer in doc["layers"]], [(True, 255), (True, 255)])
        expected = base["walk_1"].copy()
        expected.alpha_composite(overlay)
        self.assertTrue(_same(doc["frames"][1]["image"], expected))
        self.assertTrue(_same(doc["frames"][0]["image"], base["walk_0"]))


class ImportKeepLayersTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.rng = np.random.default_rng(21)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_keep_imports_visible_hidden_and_translucent_layers(self) -> None:
        stack, images = _stack_fixture(self.rng)
        ase = self.dir / "hero.aseprite"
        write_aseprite_layers(str(ase), stack, images)
        root = self.dir / "proj"
        init_project(root)
        res = import_to_project(str(ase), str(root), "hero", layers="keep")
        self.assertTrue(res["ok"])
        self.assertEqual(res["layers_imported"], 4)
        self.assertEqual(res["warnings"], [])
        asset = root / "assets" / "hero"
        saved = json.loads((asset / "layers" / "layers.json").read_text())
        self.assertEqual([s["name"] for s in saved], [s["name"] for s in stack])
        self.assertEqual([s["visible"] for s in saved], [s["visible"] for s in stack])
        self.assertEqual([s["opacity"] for s in saved], [s["opacity"] for s in stack])
        loaded = {}
        for entry, spec in zip(saved, stack):
            p = asset / "layers" / entry["file"]
            self.assertTrue(p.is_file())
            loaded[entry["id"]] = Image.open(p).convert("RGBA")
            self.assertTrue(_same(loaded[entry["id"]], images[spec["id"]]), spec["id"])
        master = Image.open(asset / "master.png").convert("RGBA")
        np.testing.assert_array_equal(np.asarray(master), np.asarray(flatten_layers(saved, loaded)))
        np.testing.assert_array_equal(_canon(master), _canon(flatten_layers(stack, images)))
        self.assertEqual(Mode8Project(root)._read_sidecar("hero")["import"]["layers"], "keep")

    def test_flatten_default_writes_no_layers(self) -> None:
        stack, images = _stack_fixture(self.rng)
        ase = self.dir / "flat.aseprite"
        write_aseprite_layers(str(ase), stack, images)
        root = self.dir / "proj"
        res = import_to_project(str(ase), str(root), "flat")
        self.assertEqual(res["layers_imported"], 0)
        self.assertEqual(res["warnings"], [])
        self.assertFalse((root / "assets" / "flat" / "layers").exists())
        master = Image.open(root / "assets" / "flat" / "master.png").convert("RGBA")
        np.testing.assert_array_equal(_canon(master), _canon(flatten_layers(stack, images)))

    def test_invalid_layers_mode_rejected(self) -> None:
        with self.assertRaises(ValueError):
            import_to_project(str(self.dir / "x.aseprite"), str(self.dir / "p"), "x", layers="merge")

    def test_keep_on_png_source_warns(self) -> None:
        png = self.dir / "one.png"
        _sprite(self.rng, 8, 8).save(png)
        res = import_to_project(str(png), str(self.dir / "p"), "one", layers="keep")
        self.assertEqual(res["layers_imported"], 0)
        self.assertTrue(any("only applies to Aseprite" in w for w in res["warnings"]))

    def test_groups_tilemaps_blend_and_cel_opacity(self) -> None:
        w = h = 8
        def solid(color, alpha=255):
            return Image.new("RGBA", (w, h), (*color, alpha))
        red, green, blue, gray = solid((200, 10, 10)), solid((10, 200, 10), 128), solid((10, 10, 200)), solid((90, 90, 90))
        layers = [
            {"name": "bg", "index": 0, "visible": True, "type": "normal", "layer_type": 0, "child_level": 0,
             "blend_mode": 0, "opacity": 255, "image_key": "bg"},
            {"name": "fx group", "index": 1, "visible": False, "type": "group", "layer_type": 1, "child_level": 0,
             "blend_mode": 0, "opacity": 255, "image_key": None},
            {"name": "spark", "index": 2, "visible": True, "type": "normal", "layer_type": 0, "child_level": 1,
             "blend_mode": 0, "opacity": 255, "image_key": "spark"},
            {"name": "tiles", "index": 3, "visible": True, "type": "tilemap", "layer_type": 2, "child_level": 0,
             "blend_mode": 0, "opacity": 255, "image_key": "tiles"},
            {"name": "tint", "index": 4, "visible": True, "type": "normal", "layer_type": 0, "child_level": 0,
             "blend_mode": 3, "opacity": 200, "image_key": "tint"},
            {"name": "ghost", "index": 5, "visible": True, "type": "normal", "layer_type": 0, "child_level": 0,
             "blend_mode": 0, "opacity": 255, "image_key": "ghost"},
        ]
        doc = {
            "size": [w, h], "color_depth": 32, "layers": layers, "tags": [], "warnings": [],
            "frames": [{
                "index": 0, "duration_ms": 100, "image": red,
                "layer_images": {"bg": red, "spark": blue, "tiles": gray, "tint": green, "ghost": blue},
                "cel_opacity": {"bg": 255, "spark": 255, "tiles": 255, "tint": 255, "ghost": 100},
            }],
        }
        ase = self.dir / "grp.aseprite"
        write_aseprite(str(ase), {"idle": red})  # a real header for the pre-parse check
        root = self.dir / "proj"
        with mock.patch("mode8.aseprite.read_aseprite", return_value=doc):
            res = import_to_project(str(ase), str(root), "grp", layers="keep")
        self.assertEqual(res["layers_imported"], 4)
        joined = "\n".join(res["warnings"])
        self.assertIn("group layer 'fx group' skipped", joined)
        self.assertIn("tilemap layer 'tiles' skipped", joined)
        self.assertIn("blend mode 3", joined)
        self.assertIn("'spark' imported hidden", joined)
        saved = json.loads((root / "assets" / "grp" / "layers" / "layers.json").read_text())
        self.assertEqual([(s["name"], s["visible"], s["opacity"]) for s in saved],
                         [("bg", True, 255), ("spark", False, 255), ("tint", True, 200), ("ghost", True, 255)])
        ghost = np.asarray(Image.open(root / "assets" / "grp" / "layers" / saved[3]["file"]).convert("RGBA"))
        self.assertTrue((ghost[..., 3] == 100).all())  # cel opacity folded into alpha
        loaded = {s["id"]: Image.open(root / "assets" / "grp" / "layers" / s["file"]).convert("RGBA") for s in saved}
        master = Image.open(root / "assets" / "grp" / "master.png").convert("RGBA")
        np.testing.assert_array_equal(np.asarray(master), np.asarray(flatten_layers(saved, loaded)))


if __name__ == "__main__":
    unittest.main()
