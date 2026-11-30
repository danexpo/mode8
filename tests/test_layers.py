"""Tests for the transactional multi-layer core and atomic wrap_shift (mode8.project)."""
from __future__ import annotations

import json
import random
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from mode8.project import (
    MAX_LAYERS,
    ConflictError,
    LayeredAssetError,
    Mode8Project,
    atomic_write_image,
    flatten_layers,
    init_project,
    png_bytes,
    sha256_file,
)

W, H = 12, 10


def rand_image(rng: np.random.Generator, size=(W, H), density=0.5) -> Image.Image:
    a = rng.integers(0, 256, (size[1], size[0], 4), dtype=np.uint8)
    mask = rng.random((size[1], size[0])) < density
    a[~mask] = 0
    # mix of opaque and translucent pixels
    a[mask & (rng.random((size[1], size[0])) < 0.6), 3] = 255
    return Image.fromarray(a, "RGBA")


def parts_image(size=(W, H)) -> Image.Image:
    im = Image.new("P", size, 0)
    pal = [0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255] + [0] * (256 * 3 - 12)
    im.putpalette(pal)
    a = np.zeros((size[1], size[0]), dtype=np.uint8)
    a[: size[1] // 2, : size[0] // 3] = 1
    a[size[1] // 2:, size[0] // 2:] = 2
    a[0, -1] = 3
    im.frombytes(a.tobytes())
    return im


class LayerTestBase(unittest.TestCase):
    # Durability (fsync) is not what these tests check (as in test_journal_fuzz): on a disk-backed temp dir
    # fsync was ~90% of the fuzz's run. Every write still goes through the real atomic temp-file + rename;
    # TestConcurrency keeps the real fsync (longer critical sections, more lock contention).
    real_fsync = False

    def setUp(self) -> None:
        if not self.real_fsync:
            fsync = mock.patch("os.fsync", lambda fd: None)
            fsync.start()
            self.addCleanup(fsync.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "proj"
        init_project(self.root, name="t")
        self.proj = Mode8Project(self.root)
        self.rng = np.random.default_rng(1234)
        self.proj.create_asset("hero", master=rand_image(self.rng, density=0.7))
        self.adir = self.root / "assets/hero"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def entries(self) -> int:
        return len(self.proj.history(limit=0))

    def master_bytes(self) -> bytes:
        return (self.adir / "master.png").read_bytes()

    def tree(self) -> dict:
        """Every file of the asset (sidecar minus bookkeeping keys) for byte-level comparison."""
        out: dict = {}
        for p in sorted(self.adir.rglob("*")):
            rel = p.relative_to(self.adir).as_posix()
            if p.is_dir():
                out[rel + "/"] = None
            elif rel == "master.m8.json":
                sc = json.loads(p.read_text())
                sc.pop("sha256", None)
                sc.pop("updated_at", None)
                out[rel] = sc
            else:
                out[rel] = p.read_bytes()
        return out

    def assert_invariant(self) -> None:
        lj = self.adir / "layers/layers.json"
        if not lj.exists():
            self.assertIsNone(self.proj.get_layers("hero"))
            return
        doc = json.loads(lj.read_text())
        layers = doc["layers"] if isinstance(doc, dict) else doc
        images = {}
        for l in layers:
            with Image.open(self.adir / "layers" / l["file"]) as im:
                images[l["id"]] = im.convert("RGBA").copy()
        self.assertEqual(png_bytes(flatten_layers(layers, images)), self.master_bytes())
        got = self.proj.get_layers("hero")
        self.assertEqual([l["id"] for l in got], [l["id"] for l in layers])
        for l in got:
            self.assertEqual(l["sha256"], sha256_file(self.adir / "layers" / l["file"]))
        on_disk = sorted(p.name for p in (self.adir / "layers").glob("*.png"))
        self.assertEqual(on_disk, sorted(l["file"] for l in layers))


class TestLayerOps(LayerTestBase):
    def test_init_and_get_layers(self) -> None:
        self.assertIsNone(self.proj.get_layers("hero"))
        before = self.master_bytes()
        n = self.entries()
        res = self.proj.init_layers("hero", "Ink")
        self.assertEqual(self.entries(), n + 1)
        self.assertEqual(self.proj.history(limit=1)[0]["op"], "layers_init")
        self.assertEqual(res["layers"][0]["id"], "base")
        self.assertEqual(res["layers"][0]["name"], "Ink")
        doc = json.loads((self.adir / "layers/layers.json").read_text())
        self.assertEqual(doc["version"], 1)
        self.assertEqual(doc["layers"], [{"id": "base", "name": "Ink", "file": "base.png",
                                          "visible": True, "opacity": 255}])
        # Fully transparent pixels already canonical -> master pixels unchanged.
        np.testing.assert_array_equal(np.array(Image.open(self.adir / "master.png")),
                                      np.array(Image.open(self.adir / "layers/base.png")))
        self.assert_invariant()
        with self.assertRaisesRegex(ValueError, "already has layers"):
            self.proj.init_layers("hero")
        self.proj.undo("hero")
        self.assertFalse((self.adir / "layers").exists(), "empty layers/ dir must be pruned on undo")
        self.assertEqual(self.master_bytes(), before)
        self.proj.redo("hero")
        self.assert_invariant()

    def test_add_layer_autoinit_single_entry(self) -> None:
        before = self.tree()
        n = self.entries()
        top = rand_image(self.rng, density=0.2)
        res = self.proj.add_layer("hero", top, layer_name="Top", opacity=128)
        self.assertEqual(self.entries(), n + 1)
        self.assertEqual(self.proj.history(limit=1)[0]["op"], "layer_add")
        self.assertEqual([l["id"] for l in res["layers"]], ["base", "layer-1"])
        self.assertEqual(res["layer_id"], "layer-1")
        for k in ("asset", "sha256", "previous_sha256", "entry_id", "layers"):
            self.assertIn(k, res)
        self.assert_invariant()
        self.proj.undo("hero")
        self.assertEqual(self.tree(), before)
        self.proj.add_layer("hero", index=0, layer_id="under")
        self.assertEqual([l["id"] for l in self.proj.get_layers("hero")], ["under", "base"])
        self.assert_invariant()

    def test_validation_errors(self) -> None:
        self.proj.add_layer("hero", layer_id="a")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.proj.add_layer("hero", layer_id="a")
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.proj.add_layer("hero", Image.new("RGBA", (W + 1, H)))
        with self.assertRaises(ValueError):
            self.proj.add_layer("hero", opacity=256)
        with self.assertRaises(ValueError):
            self.proj.add_layer("hero", layer_id="../evil")
        with self.assertRaises(ValueError):
            self.proj.add_layer("hero", index=9)
        with self.assertRaisesRegex(ValueError, "bottom"):
            self.proj.merge_layer_down("hero", "base")
        with self.assertRaises(ValueError):
            self.proj.reorder_layers("hero", ["a"])
        with self.assertRaises(ValueError):
            self.proj.save_layer("hero", "nope", Image.new("RGBA", (W, H)))
        while len(self.proj.get_layers("hero")) < MAX_LAYERS:
            self.proj.add_layer("hero")
        snap = self.tree()
        n = self.entries()
        with self.assertRaisesRegex(ValueError, "maximum"):
            self.proj.add_layer("hero")
        with self.assertRaisesRegex(ValueError, "maximum"):
            self.proj.duplicate_layer("hero", "a")
        self.assertEqual(self.entries(), n)
        self.assertEqual(self.tree(), snap)

    def test_delete_last_layer_refused(self) -> None:
        self.proj.init_layers("hero")
        with self.assertRaisesRegex(ValueError, "last"):
            self.proj.delete_layer("hero", "base")
        self.proj.add_layer("hero", layer_id="x")
        self.proj.delete_layer("hero", "base")
        self.assertEqual([l["id"] for l in self.proj.get_layers("hero")], ["x"])
        self.assertFalse((self.adir / "layers/base.png").exists())
        self.assert_invariant()
        self.proj.undo("hero")
        self.assertTrue((self.adir / "layers/base.png").exists())
        self.assert_invariant()

    def test_conflicts_leave_disk_untouched(self) -> None:
        self.proj.add_layer("hero", rand_image(self.rng), layer_id="top")
        layers = self.proj.get_layers("hero")
        msha = sha256_file(self.adir / "master.png")
        lsha = layers[1]["sha256"]
        self.proj.save_layer("hero", "top", rand_image(self.rng), expected_layer_sha256=lsha,
                             expected_sha256=msha)
        snap = self.tree()
        n = self.entries()
        with self.assertRaises(ConflictError):  # stale master hash
            self.proj.save_layer("hero", "top", rand_image(self.rng), expected_sha256=msha)
        with self.assertRaises(ConflictError) as cm:  # stale layer hash, fresh master
            self.proj.save_layer("hero", "top", rand_image(self.rng), expected_layer_sha256=lsha,
                                 expected_sha256=sha256_file(self.adir / "master.png"))
        self.assertIn("layers/top.png", cm.exception.path)
        for call in (lambda: self.proj.set_layer_props("hero", "top", visible=False, expected_sha256=msha),
                     lambda: self.proj.reorder_layers("hero", ["top", "base"], expected_sha256=msha),
                     lambda: self.proj.delete_layer("hero", "top", expected_sha256=msha),
                     lambda: self.proj.duplicate_layer("hero", "top", expected_sha256=msha),
                     lambda: self.proj.merge_layer_down("hero", "top", expected_sha256=msha),
                     lambda: self.proj.flatten_asset_layers("hero", expected_sha256=msha),
                     lambda: self.proj.add_layer("hero", expected_sha256=msha),
                     lambda: self.proj.wrap_shift("hero", 1, 1, expected_sha256=msha)):
            with self.assertRaises(ConflictError):
                call()
        self.assertEqual(self.entries(), n)
        self.assertEqual(self.tree(), snap)

    def test_save_layer_update_pins_single_entry(self) -> None:
        self.proj.init_layers("hero")
        self.proj.add_layer("hero", layer_id="ink")
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        im.putpixel((1, 1), (10, 200, 10, 255))
        im.putpixel((2, 3), (10, 200, 10, 255))
        n = self.entries()
        res = self.proj.save_layer("hero", "ink", im, update_pins=True)
        self.assertEqual(self.entries(), n + 1)
        e = self.proj.history(limit=1)[0]
        self.assertEqual(e["op"], "layer_edit")
        self.assertEqual({f["path"].split("/", 2)[2] for f in e["files"]},
                         {"master.png", "pins.png", "layers/ink.png", "layers/layers.json"})
        self.assertGreaterEqual(res["pins_changed"], 1)
        with Image.open(self.adir / "pins.png") as p:
            pins = np.array(p.convert("RGBA"))[..., 3] >= 128
        self.assertTrue(pins[1, 1] and pins[3, 2])
        self.assert_invariant()
        self.proj.undo("hero")
        self.assertFalse((self.adir / "pins.png").exists())
        self.assert_invariant()

    def test_merge_duplicate_props_reorder(self) -> None:
        self.proj.init_layers("hero")
        self.proj.add_layer("hero", rand_image(self.rng, density=0.3), layer_id="mid", opacity=100)
        dup = self.proj.duplicate_layer("hero", "mid")
        self.assertEqual([l["id"] for l in dup["layers"]], ["base", "mid", "mid-copy"])
        self.assertEqual(dup["layers"][2]["opacity"], 100)
        self.assertEqual(dup["layers"][1]["sha256"], dup["layers"][2]["sha256"])
        self.proj.set_layer_props("hero", "mid-copy", layer_name="Glow", visible=False, opacity=50)
        l = self.proj.get_layers("hero")[2]
        self.assertEqual((l["name"], l["visible"], l["opacity"]), ("Glow", False, 50))
        self.proj.reorder_layers("hero", ["mid-copy", "base", "mid"])
        self.assert_invariant()
        before = self.master_bytes()
        m = self.proj.merge_layer_down("hero", "mid")
        self.assertEqual([x["id"] for x in m["layers"]], ["mid-copy", "base"])
        self.assertEqual((m["layers"][1]["visible"], m["layers"][1]["opacity"]), (True, 255))
        self.assertEqual(self.proj.history(limit=1)[0]["op"], "layer_merge")
        self.assert_invariant()
        # Appearance preserved up to compositing rounding.
        a = np.array(Image.open(self.adir / "master.png")).astype(int)
        import io
        b = np.array(Image.open(io.BytesIO(before))).astype(int)
        self.assertLessEqual(np.abs(a - b).max(), 2)
        self.proj.undo("hero")
        self.assertEqual(self.master_bytes(), before)
        self.assert_invariant()

    def test_flatten_asset_layers(self) -> None:
        start = self.tree()
        self.proj.add_layer("hero", rand_image(self.rng), layer_id="t")
        layered = self.tree()
        master = self.master_bytes()
        res = self.proj.flatten_asset_layers("hero")
        self.assertIsNone(res["layers"])
        self.assertEqual(self.master_bytes(), master)
        self.assertFalse((self.adir / "layers").exists())
        self.assertIsNone(self.proj.get_layers("hero"))
        self.proj.undo("hero")
        self.assertEqual(self.tree(), layered)
        self.proj.undo("hero")
        self.assertEqual(self.tree(), start)

    def test_transform_layers(self) -> None:
        flip = lambda im: im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)  # noqa: E731
        # Flat asset -> plain save_master.
        before = np.array(Image.open(self.adir / "master.png"))
        res = self.proj.transform_layers("hero", flip, "flip_h")
        self.assertIsNone(res["layers"])
        np.testing.assert_array_equal(np.array(Image.open(self.adir / "master.png")), before[:, ::-1])
        self.proj.add_layer("hero", rand_image(self.rng), layer_id="t")
        snap = {l["id"]: np.array(Image.open(self.adir / "layers" / l["file"])) for l in self.proj.get_layers("hero")}
        n = self.entries()
        res = self.proj.transform_layers("hero", flip, "flip_h", provenance_patch={"note": "flipped"})
        self.assertEqual(self.entries(), n + 1)
        self.assertEqual(self.proj.history(limit=1)[0]["op"], "flip_h")
        for l in res["layers"]:
            np.testing.assert_array_equal(np.array(Image.open(self.adir / "layers" / l["file"])),
                                          snap[l["id"]][:, ::-1])
        self.assertEqual(self.proj.get_asset("hero")["sidecar"]["note"], "flipped")
        self.assert_invariant()
        # Resizing transform updates sidecar size.
        self.proj.transform_layers("hero", lambda im: im.resize((W * 2, H * 2), Image.NEAREST), "scale2x")
        self.assertEqual(self.proj.get_asset("hero")["size"], [W * 2, H * 2])
        self.assertEqual(self.proj.get_asset("hero")["sidecar"]["size"], [W * 2, H * 2])
        self.assert_invariant()

    def test_legacy_save_layer_stack_still_list_and_interoperable(self) -> None:
        base = rand_image(self.rng)
        self.proj.save_layer_stack("hero", [{"id": "base"}, {"id": "top", "opacity": 90}],
                                   {"base": base, "top": rand_image(self.rng, density=0.2)})
        self.assertIsInstance(json.loads((self.adir / "layers/layers.json").read_text()), list)
        self.assertEqual([l["id"] for l in self.proj.get_layers("hero")], ["base", "top"])
        self.proj.add_layer("hero", layer_id="new")
        self.assert_invariant()


class TestSaveMasterOnLayers(LayerTestBase):
    def test_error_and_flatten(self) -> None:
        self.proj.add_layer("hero", rand_image(self.rng), layer_id="t")
        layered = self.tree()
        n = self.entries()
        with self.assertRaises(LayeredAssetError) as cm:
            self.proj.save_master("hero", rand_image(self.rng))
        self.assertEqual(cm.exception.asset, "hero")
        self.assertEqual(cm.exception.layer_count, 2)
        self.assertIsInstance(cm.exception, ValueError)
        with self.assertRaises(ValueError):
            self.proj.save_master("hero", rand_image(self.rng), on_layers="bogus")
        self.assertEqual(self.entries(), n)
        self.assertEqual(self.tree(), layered)
        new = rand_image(self.rng)
        res = self.proj.save_master("hero", new, on_layers="flatten")
        self.assertEqual(res["layers_dropped"], 2)
        self.assertEqual(self.entries(), n + 1)
        self.assertFalse((self.adir / "layers").exists())
        self.assertEqual(self.master_bytes(), png_bytes(new))
        self.proj.undo("hero")
        self.assertEqual(self.tree(), layered)
        self.assert_invariant()
        self.proj.redo("hero")
        self.assertFalse((self.adir / "layers").exists())
        self.assertEqual(self.master_bytes(), png_bytes(new))
        # Flat assets keep the old behaviour regardless of on_layers.
        self.proj.save_master("hero", rand_image(self.rng))
        self.proj.save_master("hero", rand_image(self.rng), on_layers="flatten")


class TestWrapShift(LayerTestBase):
    def _arr(self, rel: str) -> np.ndarray:
        with Image.open(self.adir / rel) as im:
            return np.array(im)

    def test_shift_everything_one_entry(self) -> None:
        self.proj.add_layer("hero", rand_image(self.rng, density=0.3), layer_id="top", opacity=200)
        self.proj.save_layer("hero", "top", rand_image(self.rng, density=0.3), update_pins=True)
        atomic_write_image(self.adir / "parts.png", parts_image())
        before = self.tree()
        arrs = {rel: self._arr(rel) for rel in ("master.png", "layers/base.png", "layers/top.png",
                                               "pins.png", "parts.png")}
        with Image.open(self.adir / "parts.png") as p:
            pal_before = p.getpalette()
        n = self.entries()
        res = self.proj.wrap_shift("hero", 3, -2)
        self.assertEqual(self.entries(), n + 1)
        self.assertFalse(res["noop"])
        self.assertEqual(sorted(res["shifted"]), sorted(arrs))
        self.assertEqual((res["dx"], res["dy"]), (3, H - 2))
        e = self.proj.history(limit=1)[0]
        self.assertEqual(e["op"], "wrap_shift")
        self.assertEqual(res["entry_id"], e["id"])
        self.assertEqual(res["sha256"], sha256_file(self.adir / "master.png"))
        self.assertEqual(res["pins_sha256"], sha256_file(self.adir / "pins.png"))
        self.assertEqual([l["id"] for l in res["layers"]], ["base", "top"])
        for rel, a in arrs.items():
            np.testing.assert_array_equal(self._arr(rel), np.roll(a, (-2, 3), axis=(0, 1)), err_msg=rel)
        with Image.open(self.adir / "parts.png") as p:
            self.assertEqual(p.mode, "P")
            self.assertEqual(p.getpalette(), pal_before)
        self.assert_invariant()
        self.proj.undo("hero")
        self.assertEqual(self.tree(), before)
        self.proj.redo("hero")
        self.assert_invariant()

    def test_flat_asset_and_noop(self) -> None:
        a = self._arr("master.png")
        n = self.entries()
        for dx, dy in ((0, 0), (W, 0), (-W, 2 * H)):
            res = self.proj.wrap_shift("hero", dx, dy)
            self.assertEqual(res, {"asset": "hero", "noop": True,
                                   "sha256": sha256_file(self.adir / "master.png"), "shifted": []})
        self.assertEqual(self.entries(), n)
        res = self.proj.wrap_shift("hero", W + 1, 0)
        self.assertEqual(res["shifted"], ["master.png"])
        self.assertIsNone(res["layers"])
        self.assertIsNone(res["pins_sha256"])
        np.testing.assert_array_equal(self._arr("master.png"), np.roll(a, 1, axis=1))
        self.assertIsNone(self.proj.get_layers("hero"))


class TestConcurrency(LayerTestBase):
    real_fsync = True

    def test_concurrent_add_layers(self) -> None:
        errors: list[BaseException] = []
        barrier = threading.Barrier(4)

        def worker(i: int) -> None:
            try:
                p = Mode8Project(self.root) if i % 2 else self.proj
                barrier.wait()
                for _ in range(3):
                    p.add_layer("hero", rand_image(np.random.default_rng(i)), layer_name=f"w{i}")
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        layers = self.proj.get_layers("hero")
        self.assertEqual(len(layers), 1 + 4 * 3)
        self.assertEqual(len({l["id"] for l in layers}), len(layers))
        self.assertEqual(sum(1 for e in self.proj.history(limit=0) if e["op"] == "layer_add"), 12)
        self.assert_invariant()


class TestFuzz(LayerTestBase):
    STEPS = 200

    def test_randomized_ops_invariant_and_full_undo_redo(self) -> None:
        rnd = random.Random(8)
        rng = np.random.default_rng(8)
        # Seed optional sidecar layers so wrap_shift exercises them.
        atomic_write_image(self.adir / "parts.png", parts_image())
        start = self.tree()
        journaled = 0
        flip = lambda im: im.transpose(Image.Transpose.FLIP_TOP_BOTTOM)  # noqa: E731
        for step in range(self.STEPS):
            layers = self.proj.get_layers("hero")
            ids = [l["id"] for l in layers] if layers else []
            msha = sha256_file(self.adir / "master.png")
            choices = ["add", "wrap", "transform"]
            if layers is None:
                choices += ["init", "init"]
            else:
                choices += ["save", "save", "props", "reorder", "dup", "delete", "merge", "flatten_rare",
                            "save_master_flatten_rare"]
            op = rnd.choice(choices)
            if op.endswith("_rare") and rnd.random() > 0.15:
                op = "save"
            n = self.entries()
            noop = False
            try:
                if op == "init":
                    self.proj.init_layers("hero", expected_sha256=msha)
                elif op == "add":
                    img = rand_image(rng, density=rnd.random()) if rnd.random() < 0.7 else None
                    idx = rnd.randint(0, len(ids) if layers else 1) if rnd.random() < 0.5 else None
                    self.proj.add_layer("hero", img, index=idx, visible=rnd.random() < 0.85,
                                        opacity=rnd.choice([0, 64, 128, 200, 255, 255]),
                                        expected_sha256=msha, actor=rnd.choice(["human", "agent"]))
                elif op == "save":
                    lid = rnd.choice(ids)
                    lsha = next(l["sha256"] for l in layers if l["id"] == lid)
                    self.proj.save_layer("hero", lid, rand_image(rng, density=rnd.random()),
                                         expected_layer_sha256=lsha, update_pins=rnd.random() < 0.4,
                                         expected_sha256=msha)
                elif op == "props":
                    self.proj.set_layer_props("hero", rnd.choice(ids), visible=rnd.random() < 0.7,
                                              opacity=rnd.randint(0, 255), layer_name=f"L{step}",
                                              expected_sha256=msha)
                elif op == "reorder":
                    order = ids[:]
                    rnd.shuffle(order)
                    self.proj.reorder_layers("hero", order, expected_sha256=msha)
                elif op == "dup":
                    self.proj.duplicate_layer("hero", rnd.choice(ids), expected_sha256=msha)
                elif op == "delete":
                    self.proj.delete_layer("hero", rnd.choice(ids), expected_sha256=msha)
                elif op == "merge":
                    self.proj.merge_layer_down("hero", rnd.choice(ids), expected_sha256=msha)
                elif op == "flatten_rare":
                    self.proj.flatten_asset_layers("hero", expected_sha256=msha)
                elif op == "save_master_flatten_rare":
                    self.proj.save_master("hero", rand_image(rng), expected_sha256=msha,
                                          on_layers="flatten", actor="human")
                elif op == "wrap":
                    res = self.proj.wrap_shift("hero", rnd.randint(-15, 15), rnd.choice([0, 0, -3, 7, H]),
                                               expected_sha256=msha)
                    noop = res["noop"]
                elif op == "transform":
                    self.proj.transform_layers("hero", flip, "flip_v", expected_sha256=msha)
                ok = True
            except ValueError as exc:
                ok = False
                # Only the documented refusals are expected here.
                self.assertRegex(str(exc), "last remaining|bottom layer|maximum", msg=f"step {step} {op}")
            expect = 1 if ok and not noop else 0
            self.assertEqual(self.entries(), n + expect, f"step {step} {op}: one entry per op")
            journaled += expect
            self.assert_invariant()
        self.assertGreater(journaled, 150)
        end = self.tree()
        for _ in range(journaled):
            self.proj.undo("hero")
        self.assertEqual(self.tree(), start)
        self.assertFalse((self.adir / "layers").exists())
        for _ in range(journaled):
            self.proj.redo("hero")
            self.assert_invariant()
        self.assertEqual(self.tree(), end)


if __name__ == "__main__":
    unittest.main()
