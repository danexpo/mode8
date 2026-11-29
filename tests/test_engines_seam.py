"""Tests for the multi-engine export seam: `mode8.engines` + its dispatch from `export_sprites`.

Engine modules are mocked by injecting `mode8.engines.<fmt>` into `sys.modules`, so these tests only
exercise the seam (context construction, atlas forcing, pivot / palette / options resolution and
report wiring), never a concrete engine writer.
"""
from __future__ import annotations

import dataclasses
import json
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from mode8 import engines
from mode8.boxes import pivot_from_master
from mode8.engines import ENGINE_FORMATS, EXPERIMENTAL_ENGINE_FORMATS, ExportContext
from mode8.export import DEFAULT_EXPORT_FORMATS, EXPORT_FORMATS, export_sprites
from mode8.pixelize import load_palette, resolve_palette

COLORS = [(200, 40, 40, 255), (40, 160, 60, 255), (50, 80, 200, 255), (220, 200, 40, 255)]
V08_FORMATS = ("atlas", "godot", "gif", "godot_scene", "normal", "emission")


def _cell(w: int, h: int, color, shift: int = 0) -> Image.Image:
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    px = im.load()
    for y in range(4, h - 2):
        for x in range(3 + shift, w - 3 + shift):
            px[x, y] = color
    return im


def _ctx(**over) -> ExportContext:
    frame = _cell(8, 8, COLORS[0])
    base = dict(
        name="hero", out_dir="out", frames={"idle": frame}, atlas=frame, atlas_png="out/hero_atlas.png",
        meta={"frames": {}}, animations={}, fps=8, palette=None, pivot=[4, 8], options={},
    )
    base.update(over)
    return ExportContext(**base)


class _FakeEngine:
    """Stand-in for an engine module: records every context and writes one marker file."""

    def __init__(self, fmt: str):
        self.fmt = fmt
        self.calls: list[ExportContext] = []
        self.module = types.ModuleType(f"mode8.engines.{fmt}")
        self.module.write = self.write

    def write(self, ctx: ExportContext) -> dict:
        self.calls.append(ctx)
        path = str(Path(ctx.out_dir) / f"{ctx.name}.{self.fmt}.txt")
        Path(path).write_text(self.fmt, encoding="utf-8")
        return {"format": self.fmt, "files": [path, ctx.atlas_png]}


def _install(*fakes: _FakeEngine):
    return mock.patch.dict(sys.modules, {f"mode8.engines.{f.fmt}": f.module for f in fakes})


class EngineSeamTests(unittest.TestCase):
    def test_format_constants(self) -> None:
        self.assertEqual(ENGINE_FORMATS, ("pixi", "phaser", "love2d", "css", "indexed", "unity"))
        self.assertEqual(EXPERIMENTAL_ENGINE_FORMATS, ("unity",))
        self.assertEqual(EXPORT_FORMATS, V08_FORMATS + ENGINE_FORMATS)
        self.assertEqual(DEFAULT_EXPORT_FORMATS, ("atlas", "godot", "gif"))

    def test_format_stability(self) -> None:
        stab = engines.format_stability()
        self.assertEqual(list(stab), list(ENGINE_FORMATS))
        self.assertEqual(stab["unity"], "experimental")
        self.assertEqual({f for f, s in stab.items() if s == "stable"}, set(ENGINE_FORMATS) - {"unity"})
        self.assertTrue(engines.is_experimental("unity"))
        self.assertFalse(engines.is_experimental("pixi"))
        with self.assertRaises(ValueError):
            engines.is_experimental("godot")

    def test_context_is_frozen(self) -> None:
        ctx = _ctx()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            ctx.name = "other"  # type: ignore[misc]
        with self.assertRaises(dataclasses.FrozenInstanceError):
            ctx.pivot = [0, 0]  # type: ignore[misc]
        self.assertEqual(
            [f.name for f in dataclasses.fields(ExportContext)],
            ["name", "out_dir", "frames", "atlas", "atlas_png", "meta", "animations", "fps",
             "palette", "pivot", "options"],
        )

    def test_unknown_format_raises(self) -> None:
        for bad in ("bogus", "godot", "atlas", "", "../pixi", "engines"):
            with self.subTest(fmt=bad), self.assertRaises(ValueError):
                engines.write(bad, _ctx())

    def test_write_dispatches_lazily(self) -> None:
        fake = _FakeEngine("phaser")
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        ctx = _ctx(out_dir=tmp)
        with _install(fake):
            out = engines.write("phaser", ctx)
        self.assertEqual(out["format"], "phaser")
        self.assertEqual(fake.calls, [ctx])

    def test_write_rejects_non_dict_report(self) -> None:
        mod = types.ModuleType("mode8.engines.css")
        mod.write = lambda ctx: ["not", "a", "dict"]
        with mock.patch.dict(sys.modules, {"mode8.engines.css": mod}), self.assertRaises(TypeError):
            engines.write("css", _ctx())


class ExportDispatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.frames = self.tmp / "frames"
        self.frames.mkdir()
        for i, n in enumerate(["idle", "walk_0", "walk_1", "attack"]):
            _cell(16, 20, COLORS[i], shift=i % 2).save(self.frames / f"hero_{n}.png")

    def _bytes(self, out: Path) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in sorted(out.iterdir())}

    def test_default_formats_deterministic_and_unchanged(self) -> None:
        a = export_sprites(str(self.frames), str(self.tmp / "a"), name="hero")
        b = export_sprites(str(self.frames), str(self.tmp / "b"), name="hero")
        # The new keywords are inert when no engine format is requested.
        c = export_sprites(str(self.frames), str(self.tmp / "c"), name="hero",
                           palette=[(1, 2, 3)], engine_options={"pixels_per_unit": 16})
        self.assertEqual(a["formats"], ["atlas", "godot", "gif"])
        # BC17: one GIF per animation (<name>_<anim>.gif) next to <name>.gif (the idle loop).
        self.assertEqual(set(self._bytes(self.tmp / "a")),
                         {"hero_atlas.png", "hero_atlas.json", "hero.tres", "hero.gif",
                          "hero_idle.gif", "hero_walk.gif", "hero_attack.gif"})
        self.assertEqual(self._bytes(self.tmp / "a"), self._bytes(self.tmp / "b"))
        self.assertEqual(self._bytes(self.tmp / "a"), self._bytes(self.tmp / "c"))
        for res in (a, b, c):
            self.assertFalse(set(res) & set(ENGINE_FORMATS))

    def test_all_v08_formats_deterministic(self) -> None:
        kw = dict(name="hero", formats=list(V08_FORMATS), master=str(self.frames / "hero_idle.png"))
        export_sprites(str(self.frames), str(self.tmp / "a"), **kw)
        export_sprites(str(self.frames), str(self.tmp / "b"), **kw)
        self.assertEqual(self._bytes(self.tmp / "a"), self._bytes(self.tmp / "b"))

    def test_engine_format_forces_atlas_and_builds_context(self) -> None:
        fake = _FakeEngine("pixi")
        out = self.tmp / "out"
        with _install(fake):
            res = export_sprites(str(self.frames), str(out), name="hero", formats=["pixi"],
                                 palette=["#ff0000", (0, 255, 0), "#FF0000"],
                                 engine_options={"pixels_per_unit": 16})
        self.assertEqual(len(fake.calls), 1)
        ctx = fake.calls[0]
        atlas_png = str(out / "hero_atlas.png")
        atlas_json = out / "hero_atlas.json"
        # Atlas PNG + JSON are written even though `atlas` was not requested.
        self.assertTrue(Path(atlas_png).is_file())
        self.assertTrue(atlas_json.is_file())
        self.assertEqual(res["atlas"]["json"], str(atlas_json))
        self.assertEqual(json.loads(atlas_json.read_text(encoding="utf-8")), ctx.meta)
        self.assertEqual(ctx.atlas_png, atlas_png)
        self.assertEqual(ctx.atlas.size, tuple(res["atlas"]["size"]))
        self.assertEqual(ctx.meta["meta"]["image"], "hero_atlas.png")
        # Context fields.
        self.assertEqual(ctx.name, "hero")
        self.assertEqual(ctx.out_dir, str(out))
        self.assertEqual(list(ctx.frames), res["frames"])
        self.assertEqual(ctx.animations, res["animations"])
        self.assertEqual(ctx.fps, 8)
        self.assertIsNone(ctx.palette)  # only `indexed` reads (and resolves) the palette
        self.assertEqual(ctx.options, {"pixels_per_unit": 16})
        # no master -> the feet pivot of the `idle` frame, exactly like the Godot scene
        with Image.open(self.frames / "hero_idle.png") as idle:
            self.assertEqual(ctx.pivot, pivot_from_master(idle.convert("RGBA")))
        # Report wiring.
        self.assertEqual(res["pixi"]["format"], "pixi")
        self.assertIn(str(out / "hero.pixi.txt"), res["files"])
        self.assertEqual(res["files"].count(atlas_png), 1)
        self.assertNotIn("tres", " ".join(res["files"]))
        self.assertNotIn("gif", res)

    def test_pivot_from_master(self) -> None:
        fake = _FakeEngine("love2d")
        master = _cell(16, 20, COLORS[0], shift=1)
        with _install(fake):
            export_sprites(str(self.frames), str(self.tmp / "img"), name="hero", formats=["love2d"], master=master)
            export_sprites(str(self.frames), str(self.tmp / "path"), name="hero", formats=["love2d"],
                           master=str(self.frames / "hero_walk_0.png"))
        # The pivot is measured on what the engine draws: the idle frame wins over `master`
        # (boxes.pivot_reference), so frames re-inked by `mode8 anim` never stand 1 px into the floor.
        with Image.open(self.frames / "hero_idle.png") as idle:
            from_idle = pivot_from_master(idle.convert("RGBA"))
        self.assertNotEqual(from_idle, pivot_from_master(master))
        self.assertEqual(fake.calls[0].pivot, from_idle)
        self.assertEqual(fake.calls[1].pivot, from_idle)
        # Without an idle frame, `master` (image or path) decides.
        walk = [str(self.frames / "hero_walk_0.png"), str(self.frames / "hero_walk_1.png")]
        with _install(fake):
            export_sprites(walk, str(self.tmp / "walk"), name="hero", formats=["love2d"], master=master)
        expected = pivot_from_master(master)
        self.assertNotEqual(expected, [8, 20])
        self.assertEqual(fake.calls[2].pivot, expected)

    def test_palette_resolution(self) -> None:
        fake = _FakeEngine("indexed")
        path = resolve_palette("nes_crimson_hero")
        want = [tuple(int(v) for v in row) for row in load_palette(path)]
        with _install(fake):
            for i, pal in enumerate(["nes_crimson_hero", path, Path(path)]):
                export_sprites(str(self.frames), str(self.tmp / f"o{i}"), name="hero", formats=["indexed"], palette=pal)
            export_sprites(str(self.frames), str(self.tmp / "none"), name="hero", formats=["indexed"])
        for ctx in fake.calls[:3]:
            self.assertEqual(ctx.palette, want)
            self.assertTrue(all(isinstance(c, tuple) and all(type(v) is int for v in c) for c in ctx.palette))
        self.assertIsNone(fake.calls[3].palette)
        self.assertEqual(fake.calls[3].options, {})

    def test_bad_engine_inputs_fail_before_writing(self) -> None:
        fakes = [_FakeEngine("pixi"), _FakeEngine("indexed")]
        cases = [
            dict(palette="no_such_palette_anywhere"),
            dict(palette=["#12345"]),
            dict(palette=[(0, 0, 256)]),
            dict(palette=[]),
            dict(palette=42),
            dict(engine_options=["pixels_per_unit", 16]),
        ]
        with _install(*fakes):
            for i, kw in enumerate(cases):
                out = self.tmp / f"bad{i}"
                with self.subTest(kw=kw), self.assertRaises(ValueError):
                    export_sprites(str(self.frames), str(out), name="hero", formats=["pixi", "indexed"], **kw)
                self.assertFalse(out.exists())
        self.assertEqual([f.calls for f in fakes], [[], []])

    def test_palette_only_resolved_for_indexed(self) -> None:
        fake = _FakeEngine("pixi")
        with _install(fake):
            for i, pal in enumerate(["no_such_palette_anywhere", ["#12345"], 42]):
                export_sprites(str(self.frames), str(self.tmp / f"p{i}"), name="hero", formats=["pixi"], palette=pal)
        self.assertEqual(len(fake.calls), 3)
        self.assertTrue(all(c.palette is None for c in fake.calls))

    def test_indexed_palette_is_normalized(self) -> None:
        fake = _FakeEngine("indexed")
        with _install(fake):
            export_sprites(str(self.frames), str(self.tmp / "o"), name="hero", formats=["indexed"],
                           palette=["#ff0000", (0, 255, 0), "#FF0000"])
        self.assertEqual(fake.calls[0].palette, [(255, 0, 0), (0, 255, 0)])

    def test_multiple_engines_share_one_context_alongside_v08(self) -> None:
        fakes = [_FakeEngine(f) for f in ("pixi", "phaser", "unity")]
        out = self.tmp / "out"
        with _install(*fakes):
            res = export_sprites(str(self.frames), str(out), name="hero",
                                 formats=["atlas", "godot", "pixi", "phaser", "unity", "gif"])
        ctxs = [f.calls[0] for f in fakes]
        self.assertTrue(all(c is ctxs[0] for c in ctxs))
        for f in ("pixi", "phaser", "unity"):
            self.assertEqual(res[f]["format"], f)
        self.assertIn("godot", res)
        self.assertIn("gif", res)
        # The v0.8 outputs are byte-identical to an export without the engine formats.
        export_sprites(str(self.frames), str(self.tmp / "ref"), name="hero")
        ref = self._bytes(self.tmp / "ref")
        got = self._bytes(out)
        self.assertEqual({k: got[k] for k in ref}, ref)


class SeamReviewRegressionTests(unittest.TestCase):
    """Regressions for the v0.9 library review (these use the real engine writers)."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.frames = self.tmp / "frames"
        self.frames.mkdir()
        # Off-centre, floating bodies: the feet pivot is nowhere near bottom-centre of the canvas.
        for i in range(2):
            im = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
            for y in range(2, 12):
                for x in range(3, 9):
                    im.putpixel((x, y), (200, 20, 30 + i, 255))
            im.save(self.frames / f"idle_{i}.png")

    def _pixi(self, out: Path) -> dict:
        return json.loads((out / "h_pixi.json").read_text(encoding="utf-8"))

    def test_engine_pivot_matches_godot_scene_without_master(self) -> None:
        alone = export_sprites(str(self.frames), str(self.tmp / "alone"), name="h", formats=["pixi", "unity"])
        both = export_sprites(str(self.frames), str(self.tmp / "both"), name="h",
                              formats=["godot_scene", "pixi", "unity"])
        scene_pivot = both["godot_scene"]["pivot"]
        self.assertEqual(scene_pivot, [6, 12])
        a, b = self._pixi(self.tmp / "alone"), self._pixi(self.tmp / "both")
        self.assertEqual(a["meta"]["mode8"]["pivot"], scene_pivot)
        self.assertEqual(b["meta"]["mode8"]["pivot"], scene_pivot)
        self.assertEqual(a["frames"], b["frames"])
        self.assertEqual(a["frames"]["idle_0"]["anchor"], {"x": 6 / 16, "y": 12 / 16})
        self.assertEqual((self.tmp / "alone" / "h_atlas.png.meta").read_bytes(),
                         (self.tmp / "both" / "h_atlas.png.meta").read_bytes())

    def test_engine_pivot_prefers_idle_frame(self) -> None:
        idle = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
        idle.paste((10, 200, 10, 255), (9, 4, 15, 14))
        idle.save(self.frames / "idle.png")
        fake = _FakeEngine("pixi")
        with _install(fake):
            res = export_sprites(str(self.frames), str(self.tmp / "o"), name="h", formats=["pixi", "godot_scene"])
        self.assertEqual(fake.calls[0].pivot, pivot_from_master(idle))
        self.assertEqual(fake.calls[0].pivot, res["godot_scene"]["pivot"])

    def test_failing_engine_leaves_out_dir_untouched(self) -> None:
        semi = self.tmp / "semi"
        semi.mkdir()
        im = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
        im.putpixel((2, 2), (10, 20, 30, 128))
        im.save(semi / "idle_0.png")
        cases = [
            (semi, ["atlas", "godot", "pixi", "indexed", "gif"], {}),
            (self.frames, ["atlas", "godot", "godot_scene", "pixi", "unity", "gif"], {"pixels_per_unit": 0}),
            (self.frames, ["atlas", "pixi", "unity"], {"pixels_per_unit": 4097}),
            (self.frames, ["atlas", "pixi", "unity"], {"pixels_per_unit": True}),
            (self.frames, ["atlas", "pixi", "unity"], {"pixels_per_unit": "16"}),
            (self.frames, ["atlas", "indexed"], {}),  # off-palette colours
        ]
        for i, (src, formats, opts) in enumerate(cases):
            out = self.tmp / f"bad{i}"
            kw = {"palette": [(1, 2, 3)]} if i == len(cases) - 1 else {}
            with self.subTest(formats=formats, opts=opts), self.assertRaises(ValueError):
                export_sprites(str(src), str(out), name="h", formats=formats, engine_options=opts, **kw)
            self.assertFalse(out.exists(), formats)
        # An existing out_dir is left byte-for-byte as it was.
        out = self.tmp / "existing"
        out.mkdir()
        (out / "keep.txt").write_text("keep", encoding="utf-8")
        with self.assertRaises(ValueError):
            export_sprites(str(semi), str(out), name="h", formats=["atlas", "indexed"])
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["keep.txt"])

    def test_engine_validate_hook_runs_before_any_write(self) -> None:
        fake = _FakeEngine("pixi")
        checked: list = []

        def validate(ctx):
            checked.append(ctx)
            raise ValueError("nope")

        fake.module.validate = validate
        out = self.tmp / "hook"
        with _install(fake), self.assertRaisesRegex(ValueError, "nope"):
            export_sprites(str(self.frames), str(out), name="h", formats=["atlas", "godot", "pixi", "gif"])
        self.assertEqual(len(checked), 1)
        self.assertEqual(fake.calls, [])
        self.assertFalse(out.exists())
        with _install(fake), self.assertRaisesRegex(ValueError, "nope"):
            engines.validate("pixi", _ctx())
        with self.assertRaises(ValueError):
            engines.validate("godot", _ctx())

    def test_export_name_must_be_a_plain_stem_for_every_format(self) -> None:
        bad_names = ["", "  ", "../x", "a/b", "a\\b", "..", ".hidden", "a..b", "x\ny", "tab\tx", "c:d",
                     "a*b", "q?", "x" * 129, None, 7]
        format_sets = [None, ["atlas"], ["gif"], ["godot"], ["pixi"], ["css"], ["unity"], ["love2d"]]
        for formats in format_sets:
            for i, bad in enumerate(bad_names):
                out = self.tmp / f"n_{formats[0] if formats else 'default'}_{i}"
                with self.subTest(formats=formats, name=bad), self.assertRaises(ValueError):
                    export_sprites(str(self.frames), str(out), name=bad, formats=formats)
                self.assertFalse(out.exists())
        self.assertFalse((self.tmp / "x").exists())
        for ok in ("hero", "hero.v2", "Hero-1_v2", "x" * 128):
            res = export_sprites(str(self.frames), str(self.tmp / "ok"), name=ok, formats=["atlas"])
            self.assertEqual(res["name"], ok)
        # v1: one output-name rule everywhere (mode8.errors.validate_output_name): no spaces / '#' / '()'.
        for bad in ("Hero #1 (v2)", "x" * 129, "-lead"):
            with self.subTest(name=bad), self.assertRaises(ValueError):
                export_sprites(str(self.frames), str(self.tmp / "ok2"), name=bad, formats=["atlas"])


if __name__ == "__main__":
    unittest.main()


class StabilityTagTests(unittest.TestCase):
    def test_every_engine_report_carries_its_stability(self):
        import tempfile
        from pathlib import Path
        from PIL import Image
        from mode8.engines import ENGINE_FORMATS, format_stability
        from mode8.export import export_sprites
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"; src.mkdir()
            im = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
            for x in range(2, 6):
                for y in range(2, 8):
                    im.putpixel((x, y), (200, 40, 40, 255))
            im.save(src / "idle_0.png")
            res = export_sprites(str(src), str(Path(td) / "out"), name="s", formats=list(ENGINE_FORMATS))
            for fmt, stab in format_stability().items():
                self.assertEqual(res[fmt]["stability"], stab, fmt)
