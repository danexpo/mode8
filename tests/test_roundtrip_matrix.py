"""Round-trip matrix: every art type / starter asset kind through Aseprite and every stable export.

For each case -- an animated character (frames + animation map), a UI piece with state frames, an
animated prop, a static prop, a seamless tile, an isometric block, a layered asset, and one
synthetic asset per `gen.ART_TYPES` entry -- the suite checks

* project -> `write_aseprite` (flattened frames, with animation tags and the asset palette)
  -> `read_aseprite`: frame count, tags, durations, palette, composited pixels;
* -> `import_to_project(layers="flatten")` into a fresh project: master pixels, every animation
  (name, frame pixels in order, fps, loop) and the imported palette;
* layered: project -> `write_aseprite_layers` -> `read_aseprite` (layer names / order / visibility
  / opacity / per-layer pixels) -> `import_to_project(layers="keep")` (the same stack, master =
  flatten(stack)) and `layers="flatten"` (no stack, same master);
* project -> `export_sprites(formats=<every stable export format>)` succeeds and writes every
  format's report.

Pixels are compared canonically (fully transparent pixels compare equal whatever their RGB).
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from mode8.aseprite import read_aseprite, write_aseprite, write_aseprite_layers
from mode8.export import EXPORT_FORMATS, export_sprites
from mode8.gen import ART_TYPE_ORDER, ART_TYPES
from mode8.importer import import_to_project
from mode8.pixelize import load_palette, resolve_palette
from mode8.project import Mode8Project, flatten_layers, init_project
from mode8.schema import formats_section
from mode8.starters import scaffold_project


def _canon(im: Image.Image) -> np.ndarray:
    a = np.array(im.convert("RGBA"))
    a[a[..., 3] == 0] = 0
    return a


def _load(path: Path) -> Image.Image:
    with Image.open(path) as im:
        return im.convert("RGBA")


def _palette_image(rng: np.random.Generator, size: tuple[int, int], pal: np.ndarray, transparent: bool) -> Image.Image:
    """Palette-indexed noise with a binary alpha silhouette (opaque everywhere when not transparent)."""
    w, h = size
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[..., :3] = pal[rng.integers(0, len(pal), (h, w))]
    arr[..., 3] = 255
    if transparent:
        yy, xx = np.mgrid[0:h, 0:w]
        inside = ((xx - w / 2) / (w / 2.4)) ** 2 + ((yy - h / 2) / (h / 2.2)) ** 2 <= 1
        arr[~inside] = 0
    return Image.fromarray(arr, "RGBA")


STABLE_EXPORTS = [f for f, spec in formats_section()["export"].items() if spec["stability"] == "stable"]


class RoundTripMatrix(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Building the fixture projects skips fsync (durability is not what this suite checks; on a
        # disk-backed temp dir it is most of the two scaffolds' time). Every write is still atomic.
        with mock.patch("os.fsync", lambda fd: None):
            cls._build_fixtures()

    @classmethod
    def _build_fixtures(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="mode8-rtm-"))
        plat = cls.tmp / "platformer"
        iso = cls.tmp / "isometric"
        scaffold_project(plat, "platformer")
        scaffold_project(iso, "isometric")
        cls.plat = Mode8Project(plat)
        cls.iso = Mode8Project(iso)
        # A layered asset: the chest prop promoted to a 3-layer stack (an opaque overlay plus a hidden,
        # translucent sketch layer -- hidden layers do not contribute, so the composite stays on-palette).
        rng = np.random.default_rng(7)
        size = _load(plat / "assets/chest/master.png").size
        pal = load_palette(resolve_palette("nes_master_gothic"))
        cls.plat.add_layer("chest", _palette_image(rng, size, pal, True),
                           layer_name="Glow FX")
        cls.plat.add_layer("chest", _palette_image(rng, size, pal, True), layer_name="Sketch", visible=False,
                           opacity=77)
        # One synthetic asset per art type (default size, transparency per the art-type profile).
        art = cls.tmp / "arttypes"
        init_project(art, name="arttypes", default_palette="nes_crimson_hero")
        cls.art = Mode8Project(art)
        hero_pal = load_palette(resolve_palette("nes_crimson_hero"))
        for i, at in enumerate(ART_TYPE_ORDER):
            prof = ART_TYPES[at]
            im = _palette_image(np.random.default_rng(100 + i), tuple(prof["default_size"]), hero_pal,
                                prof["transparent"])
            cls.art.create_asset(f"art_{at}", master=im, palette="nes_crimson_hero", provenance={"art_type": at})

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # -- helpers ------------------------------------------------------------------------
    def cases(self) -> list[tuple[str, Mode8Project, str]]:
        out = [
            ("character_frames", self.plat, "hero"),
            ("ui_piece_states", self.plat, "ui_button"),
            ("ui_piece_static", self.plat, "ui_panel"),
            ("prop_animated", self.plat, "torch"),
            ("prop_static", self.plat, "coin"),
            ("tile", self.plat, "wall"),  # BC15 starters: the platformer wall tile
            ("isometric", self.iso, "house"),
            ("layered", self.plat, "chest"),
        ]
        out += [(f"art_type_{at}", self.art, f"art_{at}") for at in ART_TYPE_ORDER]
        return out

    def asset_frames(self, p: Mode8Project, name: str) -> tuple[dict[str, Image.Image], dict]:
        d = p.asset_dir(name)
        names = p.get_asset(name)["frames"]
        anims = ((p._read_sidecar(name).get("frames") or {}).get("animations")) or {}
        if names:
            return {n: _load(d / "frames" / f"{n}.png") for n in names}, anims
        return {"idle": _load(d / "master.png")}, {"idle": {"frames": ["idle"], "fps": 8, "loop": True}}

    def palette(self, p: Mode8Project, name: str) -> list[tuple[int, int, int]]:
        pal = p._read_sidecar(name).get("palette")
        return [tuple(int(v) for v in row) for row in load_palette(resolve_palette(pal))]

    def assertSamePixels(self, a: Image.Image, b: Image.Image, msg: str = "") -> None:
        self.assertEqual(a.size, b.size, msg)
        np.testing.assert_array_equal(_canon(a), _canon(b), err_msg=msg)

    def dst(self, label: str) -> Path:
        d = self.tmp / "imports" / label
        if d.exists():
            shutil.rmtree(d)
        return d

    # -- flattened Aseprite round trip -------------------------------------------------------
    def test_flattened_aseprite_roundtrip(self) -> None:
        for label, p, name in self.cases():
            with self.subTest(case=label):
                frames, anims = self.asset_frames(p, name)
                pal = self.palette(p, name)
                ase = self.tmp / "ase" / f"{label}.aseprite"
                ase.parent.mkdir(exist_ok=True)
                rep = write_aseprite(str(ase), frames, fps=8, animations=anims, palette=pal)
                self.assertEqual(sorted(rep["tags"]) if isinstance(rep["tags"], list) and rep["tags"]
                                 and isinstance(rep["tags"][0], str) else sorted(t["name"] for t in rep["tags"]),
                                 sorted(anims))
                doc = read_aseprite(str(ase))
                self.assertEqual(doc["warnings"], [])
                self.assertEqual(tuple(doc["size"]), next(iter(frames.values())).size)
                self.assertEqual([tuple(c[:3]) for c in doc["palette"][: len(pal)]], pal)
                tags = {t["name"]: t for t in doc["tags"]}
                self.assertEqual(set(tags), set(anims))
                for aname, spec in anims.items():
                    t = tags[aname]
                    seq = [doc["frames"][i] for i in range(int(t["from"]), int(t["to"]) + 1)]
                    self.assertEqual(len(seq), len(spec["frames"]), aname)
                    # Round 2 (T2): optional per-frame `durations`, in ticks of the animation's fps.
                    ticks = spec.get("durations") or [1] * len(spec["frames"])
                    self.assertEqual(len(ticks), len(spec["frames"]), aname)
                    for fname, fr, tick in zip(spec["frames"], seq, ticks):
                        self.assertSamePixels(fr["image"], frames[fname], f"{label}/{aname}/{fname}")
                        self.assertEqual(fr["duration_ms"], round(1000 * tick / spec.get("fps", 8)), aname)

                dst = self.dst(label)
                imp = import_to_project(str(ase), str(dst), name, layers="flatten")
                q = Mode8Project(dst)
                got = q.get_asset(name)
                self.assertIsNone(got["layers"])
                if label != "layered":
                    # The imported master is the `idle` frame, else the first frame.
                    want = frames.get("idle") or frames[next(iter(frames))]
                    self.assertSamePixels(_load(q.asset_dir(name) / "master.png"), want, label)
                imported_anims = (q._read_sidecar(name).get("frames") or {}).get("animations") or {}
                if len(frames) > 1:
                    self.assertEqual(set(imported_anims), set(anims), label)
                    for aname, spec in anims.items():
                        ia = imported_anims[aname]
                        self.assertEqual(ia["fps"], spec.get("fps", 8), aname)
                        self.assertEqual(ia["loop"], spec.get("loop", True), aname)
                        self.assertEqual(len(ia["frames"]), len(spec["frames"]), aname)
                        for src_f, dst_f in zip(spec["frames"], ia["frames"]):
                            self.assertSamePixels(_load(q.asset_dir(name) / "frames" / f"{dst_f}.png"),
                                                  frames[src_f], f"{label}/{aname}")
                # Palette: the imported colors are exactly the opaque (alpha >= 128) colors of the
                # frames minus the reserved #000000 outline color.
                used = {tuple(int(v) for v in px[:3]) for im in frames.values()
                        for px in _canon(im).reshape(-1, 4) if px[3] >= 128} - {(0, 0, 0)}
                gpl = q.resolve_path(f"palettes/{imp['palette']}.gpl")
                self.assertTrue(gpl.is_file(), imp)
                got_cols = {tuple(int(v) for v in row) for row in load_palette(str(gpl))}
                self.assertEqual(got_cols, used, label)
                self.assertTrue(set(pal) >= used, label)

    # -- layered Aseprite round trip -----------------------------------------------------------
    def test_layered_aseprite_roundtrip_keep_and_flatten(self) -> None:
        p, name = self.plat, "chest"
        stack = p.get_layers(name)
        self.assertEqual(len(stack), 3)
        images = {l["id"]: _load(p.asset_dir(name) / "layers" / l["file"]) for l in stack}
        master = _load(p.asset_dir(name) / "master.png")
        self.assertSamePixels(flatten_layers(stack, images), master)
        ase = self.tmp / "ase" / "chest_layers.aseprite"
        ase.parent.mkdir(exist_ok=True)
        write_aseprite_layers(str(ase), stack, images, palette=self.palette(p, name))
        doc = read_aseprite(str(ase))
        self.assertEqual(doc["warnings"], [])
        normal = [l for l in doc["layers"] if l["type"] == "normal"]
        self.assertEqual([(l["name"], l["visible"], l["opacity"]) for l in normal],
                         [(l["name"], l["visible"], l["opacity"]) for l in stack])
        self.assertEqual(len(doc["frames"]), 1)
        fr = doc["frames"][0]
        for layer, src in zip(normal, stack):
            self.assertSamePixels(fr["layer_images"][layer["image_key"]], images[src["id"]], src["name"])
        self.assertSamePixels(fr["image"], master, "composite")

        dst = self.dst("layered_keep")
        rep = import_to_project(str(ase), str(dst), name, layers="keep")
        self.assertEqual(rep.get("warnings") or [], [])
        q = Mode8Project(dst)
        got = q.get_layers(name)
        self.assertEqual([(l["name"], l["visible"], l["opacity"]) for l in got],
                         [(l["name"], l["visible"], l["opacity"]) for l in stack])
        got_images = {l["id"]: _load(q.asset_dir(name) / "layers" / l["file"]) for l in got}
        for g, s in zip(got, stack):
            self.assertSamePixels(got_images[g["id"]], images[s["id"]], s["name"])
        self.assertSamePixels(_load(q.asset_dir(name) / "master.png"), master)
        self.assertSamePixels(flatten_layers(got, got_images), _load(q.asset_dir(name) / "master.png"))

        dst = self.dst("layered_flatten")
        import_to_project(str(ase), str(dst), name, layers="flatten")
        q = Mode8Project(dst)
        self.assertIsNone(q.get_layers(name))
        self.assertFalse((q.asset_dir(name) / "layers").exists())
        self.assertSamePixels(_load(q.asset_dir(name) / "master.png"), master)

        # The layered document re-exported from the kept import is identical (stable round trip).
        ase2 = self.tmp / "ase" / "chest_layers_again.aseprite"
        q = Mode8Project(self.tmp / "imports" / "layered_keep")
        write_aseprite_layers(str(ase2), q.get_layers(name),
                              {l["id"]: _load(q.asset_dir(name) / "layers" / l["file"]) for l in q.get_layers(name)},
                              palette=self.palette(p, name))
        doc2 = read_aseprite(str(ase2))
        self.assertEqual([(l["name"], l["visible"], l["opacity"]) for l in doc2["layers"]],
                         [(l["name"], l["visible"], l["opacity"]) for l in doc["layers"]])
        self.assertSamePixels(doc2["frames"][0]["image"], fr["image"])

    # -- every stable export format ------------------------------------------------------------
    def test_every_stable_export_format(self) -> None:
        self.assertIn("atlas", STABLE_EXPORTS)
        self.assertNotIn("unity", STABLE_EXPORTS)  # experimental
        self.assertTrue(set(STABLE_EXPORTS) <= set(EXPORT_FORMATS))
        for label, p, name in self.cases():
            with self.subTest(case=label):
                frames, anims = self.asset_frames(p, name)
                src = self.tmp / "frames" / label
                src.mkdir(parents=True, exist_ok=True)
                for fname, im in frames.items():
                    im.save(src / f"{name}_{fname}.png")
                if not p.get_asset(name)["frames"]:
                    # A static asset exports its master as one PNG; `<name>_` is stripped as for any frame.
                    anims = None
                    frames = {"idle": frames["idle"]}
                parts = p.asset_dir(name) / "parts.png"
                out = self.tmp / "exports" / label
                rep = export_sprites(str(src), str(out), name=name, formats=STABLE_EXPORTS, animations=anims,
                                     master=_load(p.asset_dir(name) / "master.png"),
                                     palette=p._read_sidecar(name).get("palette"),
                                     parts=str(parts) if parts.is_file() else None)
                self.assertEqual(rep["frame_count"], len(frames))
                self.assertEqual(sorted(rep["frames"]), sorted(frames))
                for fmt in ("godot", "gif", "godot_scene", "pixi", "phaser", "love2d", "css", "indexed"):
                    self.assertIn(fmt, rep, f"{label}: no {fmt} report")
                for f in rep["files"]:
                    self.assertTrue(Path(f).is_file(), f)
                    self.assertEqual(Path(f).parent, out)
                atlas = json.loads((out / f"{name}_atlas.json").read_text(encoding="utf-8"))
                self.assertEqual(set(atlas["frames"]), set(frames))
                for engine in ("pixi", "phaser", "love2d", "css", "indexed"):
                    self.assertEqual(rep[engine]["stability"], "stable")
                for fname, im in frames.items():
                    r = atlas["frames"][fname]["frame"]
                    with Image.open(out / f"{name}_atlas.png") as a:
                        crop = a.convert("RGBA").crop((r["x"], r["y"], r["x"] + r["w"], r["y"] + r["h"]))
                    self.assertSamePixels(crop, im, f"{label}/{fname} atlas crop")


if __name__ == "__main__":
    unittest.main()
