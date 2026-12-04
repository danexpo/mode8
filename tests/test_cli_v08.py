"""CLI surface for the v0.8.0 features: `mode8 layers`, emissive presets/thresholds, quality checks,
`--sheet-cols`, `import --layers` and `aseprite export --project --asset --layers`.

Every test drives `mode8.cli.main` in-process and parses its JSON stdout. No GPU, ComfyUI or network.
"""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from mode8 import cli
from mode8.aseprite import read_aseprite, write_aseprite_layers
from mode8.project import ConflictError, LayeredAssetError, Mode8Project, flatten_layers, init_project, sha256_file

REPO_ROOT = Path(__file__).resolve().parent.parent
HERO_PAL = str(REPO_ROOT / "mode8" / "palettes" / "nes_crimson_hero.gpl")  # BC12

RED = (200, 40, 40, 255)
BLUE = (40, 60, 210, 255)
GREEN = (40, 160, 60, 255)
NEON = (57, 255, 20)      # acid neon green: glows under auto / neon
FLAME = (255, 150, 30)    # warm orange: glows under auto / flame
LEAF = (60, 120, 50)      # muted foliage green: never glows


def run_cli(*argv: str) -> tuple[int, dict]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cli.main([str(a) for a in argv])
    out = buf.getvalue().strip().splitlines()
    return code, (json.loads(out[-1]) if out else {})


def _solid(size, color, box=None) -> Image.Image:
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    if box is None:
        box = (0, 0, size[0], size[1])
    a = np.array(im)
    x0, y0, x1, y1 = box
    a[y0:y1, x0:x1] = color
    return Image.fromarray(a, "RGBA")


def _same(a: Image.Image, b: Image.Image) -> bool:
    return np.array_equal(np.asarray(a.convert("RGBA")), np.asarray(b.convert("RGBA")))


class _TmpDirTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class LayersCliTest(_TmpDirTest):
    def setUp(self) -> None:
        super().setUp()
        self.root = self.dir / "proj"
        init_project(str(self.root), name="t", default_size=(8, 8))
        self.project = Mode8Project(self.root)
        self.project.create_asset("hero", master=_solid((8, 8), RED, (1, 1, 7, 7)), actor="human")
        self.red = self.dir / "red.png"
        _solid((8, 8), RED, (0, 0, 4, 8)).save(self.red)
        self.blue = self.dir / "blue.png"
        _solid((8, 8), BLUE, (2, 2, 6, 6)).save(self.blue)
        self.green = self.dir / "green.png"
        _solid((8, 8), GREEN, (0, 6, 8, 8)).save(self.green)

    def layers(self, action: str, *extra: str, expect: int = 0) -> dict:
        code, res = run_cli("layers", action, "--project-root", self.root, "--asset", "hero", *extra)
        self.assertEqual(code, expect, res)
        return res

    def assert_master_invariant(self) -> None:
        stack = self.project.get_layers("hero")
        master = Image.open(self.project.asset_dir("hero") / "master.png").convert("RGBA")
        if stack is None:
            self.assertFalse((self.project.asset_dir("hero") / "layers" / "layers.json").exists())
            return
        images = {}
        for layer in stack:
            with Image.open(self.project.asset_dir("hero") / "layers" / layer["file"]) as im:
                images[layer["id"]] = im.convert("RGBA")
        self.assertTrue(_same(master, flatten_layers(stack, images)), "master.png must equal the flattened stack")

    def last_entry(self) -> dict:
        return self.project.history("hero", limit=1)[-1]

    def test_full_round_trip(self) -> None:
        listed = self.layers("list")
        self.assertTrue(listed["ok"])
        self.assertIsNone(listed["layers"])
        self.assertEqual(listed["master_sha256"], sha256_file(self.project.asset_dir("hero") / "master.png"))
        flat_master = Image.open(self.project.asset_dir("hero") / "master.png").convert("RGBA")

        # add: promotes the flat master to a `base` layer in the same entry
        added = self.layers("add", "--image-path", self.green, "--name", "Ground", "--layer-id", "ground")
        self.assertEqual([l["id"] for l in added["layers"]], ["base", "ground"])
        self.assertEqual(added["layer_id"], "ground")
        self.assertEqual(self.last_entry()["op"], "layer_add")
        self.assertEqual(self.last_entry()["actor"], "cli")
        self.assertTrue(self.last_entry()["meta"].get("initialized"))
        with Image.open(self.project.asset_dir("hero") / "layers" / "base.png") as im:
            self.assertTrue(_same(im, flat_master))
        self.assert_master_invariant()

        # add a blank hidden layer below `ground`, then one above `base` with an explicit opacity
        blank = self.layers("add", "--layer-id", "fx", "--position", "below:ground", "--hidden")
        self.assertEqual([l["id"] for l in blank["layers"]], ["base", "fx", "ground"])
        self.assertFalse(blank["layers"][1]["visible"])
        with Image.open(self.project.asset_dir("hero") / "layers" / "fx.png") as im:
            self.assertEqual(np.asarray(im.convert("RGBA"))[..., 3].max(), 0)
        above = self.layers("add", "--image-path", self.blue, "--layer-id", "glow", "--position", "above:base", "--opacity", "128",
                            "--actor", "agent")
        self.assertEqual([l["id"] for l in above["layers"]], ["base", "glow", "fx", "ground"])
        self.assertEqual(above["layers"][1]["opacity"], 128)
        self.assertEqual(self.last_entry()["actor"], "agent")
        top = self.layers("add", "--layer-id", "top")
        self.assertEqual(top["layers"][-1]["id"], "top")
        self.assert_master_invariant()

        # set: props only -> one entry
        before = self.layers("list")["master_sha256"]
        props = self.layers("set", "--layer-id", "fx", "--visible", "--name", "Sparks", "--opacity", "200")
        fx = next(l for l in props["layers"] if l["id"] == "fx")
        self.assertEqual((fx["visible"], fx["name"], fx["opacity"]), (True, "Sparks", 200))
        self.assertEqual(len(props["entries"]), 1)
        self.assertEqual(props["previous_sha256"], before)
        self.assertEqual(self.last_entry()["op"], "layer_props")
        # set: pixels only -> save_layer
        old_layer_sha = fx["sha256"]
        pixels = self.layers("set", "--layer-id", "fx", "--image-path", self.red,
                             "--expected-layer-sha256", old_layer_sha)
        fx2 = next(l for l in pixels["layers"] if l["id"] == "fx")
        self.assertNotEqual(fx2["sha256"], old_layer_sha)
        self.assertEqual(self.last_entry()["op"], "layer_edit")
        with Image.open(self.project.asset_dir("hero") / "layers" / "fx.png") as im:
            self.assertTrue(_same(im, Image.open(self.red)))
        self.assert_master_invariant()
        # set: pixels + props -> both applied, two entries, previous_sha256 is the pre-edit master
        before = self.layers("list")["master_sha256"]
        both = self.layers("set", "--layer-id", "fx", "--image-path", self.green, "--hidden",
                           "--expected-sha256", before)
        fx3 = next(l for l in both["layers"] if l["id"] == "fx")
        self.assertFalse(fx3["visible"])
        self.assertEqual(len(both["entries"]), 2)
        self.assertEqual(both["previous_sha256"], before)
        self.assert_master_invariant()

        # order / remove / merge / flatten
        ordered = self.layers("reorder", "--order", "ground,base,glow,fx,top")
        self.assertEqual([l["id"] for l in ordered["layers"]], ["ground", "base", "glow", "fx", "top"])
        self.assertEqual(self.last_entry()["op"], "layer_reorder")
        self.assert_master_invariant()
        removed = self.layers("delete", "--layer-id", "top")
        self.assertEqual([l["id"] for l in removed["layers"]], ["ground", "base", "glow", "fx"])
        self.assert_master_invariant()
        rendered = Image.open(self.project.asset_dir("hero") / "master.png").convert("RGBA")
        merged = self.layers("merge-down", "--layer-id", "glow")
        self.assertEqual([l["id"] for l in merged["layers"]], ["ground", "base", "fx"])
        self.assertEqual(merged["merged"], "glow")
        self.assertEqual(self.last_entry()["op"], "layer_merge")
        self.assert_master_invariant()
        self.assertTrue(_same(Image.open(self.project.asset_dir("hero") / "master.png"), rendered))
        flat = self.layers("flatten")
        self.assertIsNone(flat["layers"])
        self.assertEqual(flat["layers_dropped"], 3)
        self.assertEqual(self.last_entry()["op"], "layers_flatten")
        self.assertTrue(_same(Image.open(self.project.asset_dir("hero") / "master.png"), rendered))
        self.assert_master_invariant()
        self.assertIsNone(self.layers("list")["layers"])

        # every edit is one journal entry and undoable
        self.project.undo("hero", actor="human")
        self.assertEqual([l["id"] for l in self.project.get_layers("hero")], ["ground", "base", "fx"])
        self.assert_master_invariant()

    def test_conflicts_and_errors_are_structured(self) -> None:
        self.layers("add", "--image-path", self.green, "--layer-id", "ground")
        stale = "0" * 64
        res = self.layers("reorder", "--order", "ground,base", "--expected-sha256", stale, expect=3)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["type"], "ConflictError")
        self.assertTrue(res["error"]["conflict"])
        self.assertEqual(res["error"]["expected_sha256"], stale)
        self.assertEqual(res["error"]["actual_sha256"], self.layers("list")["master_sha256"])
        self.assertEqual([l["id"] for l in self.project.get_layers("hero")], ["base", "ground"])  # untouched

        # a stale layer hash guards pixel writes and prop-only writes alike
        for extra in (("--image-path", self.red), ("--name", "X")):
            res = self.layers("set", "--layer-id", "ground", "--expected-layer-sha256", stale, *extra, expect=3)
            self.assertEqual(res["error"]["type"], "ConflictError", extra)
        self.assertEqual(self.project.get_layers("hero")[1]["name"], "ground")

        # invalid user-supplied values are InputErrors: exit 2
        res = self.layers("set", "--layer-id", "ground", expect=2)
        self.assertEqual(res["error"]["type"], "InputError")
        res = self.layers("add", "--position", "above:nope", expect=2)
        self.assertIn("nope", res["error"]["msg"])
        res = self.layers("add", "--position", "sideways", expect=2)
        self.assertIn("position", res["error"]["msg"])
        res = self.layers("merge-down", "--layer-id", "base", expect=2)  # bottom layer
        self.assertEqual(res["error"]["type"], "InputError")
        res = self.layers("set", "--layer-id", "ground", "--opacity", "300", expect=2)
        self.assertIn("opacity", res["error"]["msg"])
        code, res = run_cli("layers", "list", "--project-root", self.dir / "missing", "--asset", "hero")
        self.assertEqual(code, 2)  # a missing project is a NotFoundError (an InputError)
        self.assertEqual(res["error"]["type"], "NotFoundError")
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                cli.main(["layers", "set", "--project-root", str(self.root), "--asset", "hero", "--layer-id", "ground",
                          "--visible", "--hidden"])

    def test_error_payload_for_layered_and_conflict_errors(self) -> None:
        from mode8.errors import error_payload

        err = error_payload(LayeredAssetError("layered", asset="hero", layer_count=3))
        self.assertEqual(err["error"]["type"], "LayeredAssetError")
        self.assertEqual((err["error"]["layered"], err["error"]["layer_count"], err["error"]["asset"]),
                         (True, 3, "hero"))
        err = error_payload(ConflictError("assets/hero/master.png", "a" * 64, "b" * 64))
        self.assertEqual((err["error"]["path"], err["error"]["expected_sha256"], err["error"]["actual_sha256"]),
                         ("assets/hero/master.png", "a" * 64, "b" * 64))
        self.assertIs(err["error"]["conflict"], True)


class EmissiveCliTest(_TmpDirTest):
    def setUp(self) -> None:
        super().setUp()
        a = np.zeros((12, 12, 4), dtype=np.uint8)
        a[1:11, 1:11] = (*LEAF, 255)
        a[2:5, 2:5] = (*NEON, 255)
        a[7:10, 7:10] = (*FLAME, 255)
        self.sprite = self.dir / "s.png"
        Image.fromarray(a, "RGBA").save(self.sprite)

    def emission(self, *extra: str) -> tuple[dict, np.ndarray]:
        out = self.dir / ("maps_" + str(abs(hash(extra))))
        code, res = run_cli("maps", self.sprite, "--out-dir", out, *extra)
        self.assertEqual(code, 0, res)
        with Image.open(res["maps"][0]["emission"]) as im:
            glow = np.asarray(im.convert("RGBA"))[..., :3].max(axis=-1) > 0
        return res, glow

    def test_maps_presets_thresholds_and_exclude(self) -> None:
        res, glow = self.emission()
        self.assertEqual((res["emissive_min_chroma"], res["emissive_min_lightness"], res["emissive_exclude"]), (0.13, 0.58, []))
        self.assertTrue(glow[3, 3] and glow[8, 8])
        self.assertFalse(glow[6, 1])  # foliage never glows
        _, glow = self.emission("--emissive", "flame")
        self.assertTrue(glow[8, 8])
        self.assertFalse(glow[3, 3])
        _, glow = self.emission("--emissive", "neon")
        self.assertTrue(glow[3, 3])
        self.assertFalse(glow[8, 8])
        res, glow = self.emission("--emissive", "none")
        self.assertFalse(glow.any())
        self.assertEqual(res["emissive_pixels"], 0)
        _, glow = self.emission("--emissive", "#3c7832")  # exact custom color (the leaf)
        self.assertTrue(glow[6, 1])
        self.assertFalse(glow[3, 3])
        res, glow = self.emission("--emissive-min-lightness", "1.0")
        self.assertEqual(res["emissive_min_lightness"], 1.0)
        self.assertFalse(glow.any())
        res, glow = self.emission("--emissive-min-chroma", "5")
        self.assertEqual(res["emissive_min_chroma"], 5.0)
        self.assertFalse(glow.any())
        res, glow = self.emission("--emissive-exclude", "#39ff14,#ff961e")
        self.assertEqual(res["emissive_exclude"], ["#39ff14", "#ff961e"])
        self.assertFalse(glow.any())
        code, res = run_cli("maps", self.sprite, "--out-dir", self.dir / "bad", "--emissive", "sparkly")
        self.assertEqual(code, 2)
        self.assertIn("preset", res["error"]["msg"])

    def test_export_threads_emission_gate(self) -> None:
        out = self.dir / "export"
        code, res = run_cli("export", self.sprite, "--out-dir", out, "--name", "s", "--formats", "atlas,emission",
                            "--emissive", "neon", "--emissive-min-chroma", "0.2", "--emissive-min-lightness", "0.5",
                            "--emissive-exclude", "#ff961e")
        self.assertEqual(code, 0, res)
        self.assertEqual((res["maps"]["emissive_min_chroma"], res["maps"]["emissive_min_lightness"], res["maps"]["emissive_exclude"]),
                         (0.2, 0.5, ["#ff961e"]))
        self.assertTrue((out / "s_atlas_e.png").is_file())
        code, res = run_cli("export", self.sprite, "--out-dir", self.dir / "export2", "--name", "s",
                            "--formats", "atlas,emission", "--emissive", "none")
        self.assertEqual(code, 0, res)
        self.assertEqual(res["maps"]["emissive_pixels"], 0)
        # defaults are unchanged when the new flags are omitted
        code, res = run_cli("export", self.sprite, "--out-dir", self.dir / "export3", "--name", "s",
                            "--formats", "atlas,emission")
        self.assertEqual((res["maps"]["emissive_min_chroma"], res["maps"]["emissive_min_lightness"], res["maps"]["emissive_exclude"]),
                         (0.13, 0.58, []))


def _noisy_sprite() -> Image.Image:
    """Contract-clean sprite (binary alpha, outlined) whose interior is sprinkled with orphan pixels."""
    a = np.zeros((16, 16, 4), dtype=np.uint8)
    a[1:15, 1:15] = (0, 0, 0, 255)
    a[2:14, 2:14] = (200, 40, 40, 255)
    for x, y in ((4, 4), (8, 5), (11, 9), (5, 11), (9, 12)):
        a[y, x] = (40, 60, 210, 255)
    return Image.fromarray(a, "RGBA")


class QualityCliTest(_TmpDirTest):
    def setUp(self) -> None:
        super().setUp()
        self.assets = self.dir / "assets"
        self.assets.mkdir()
        self.sprite = self.assets / "noisy.png"
        _noisy_sprite().save(self.sprite)

    def test_lint_quality_flags(self) -> None:
        code, res = run_cli("lint", self.sprite)
        self.assertEqual(code, 0, res)
        self.assertNotIn("quality", res)
        code, res = run_cli("lint", self.sprite, "--quality")
        self.assertEqual(code, 0, res)  # advisory: contract lint still governs the exit code
        self.assertTrue(res["pass"])
        self.assertFalse(res["quality"]["pass"])
        self.assertIn("orphan_pixels", [i["rule"] for i in res["quality"]["issues"]])
        self.assertNotIn("strict", res["quality"])  # --quality-strict only changes the exit code (all surfaces)
        code, res = run_cli("lint", self.sprite, "--quality-strict")
        self.assertEqual(code, 1, res)
        self.assertNotIn("strict", res["quality"])
        code, res = run_cli("lint", self.sprite, "--quality-rules", "jaggies")
        self.assertEqual(code, 0, res)
        self.assertEqual(res["quality"]["rules"], ["jaggies"])
        code, res = run_cli("lint", self.sprite, "--quality-strict", "--quality-rules", "jaggies")
        self.assertEqual(code, 0, res)  # no jaggies on a square
        code, res = run_cli("lint", self.sprite, "--quality-rules", "sparkle")
        self.assertEqual(code, 2)
        self.assertEqual(res["error"]["type"], "InputError")
        self.assertIn("sparkle", res["error"]["msg"])

    def test_verify_quality_flags(self) -> None:
        code, res = run_cli("verify", "--assets-dir", self.assets)
        self.assertEqual(code, 0, res)
        self.assertNotIn("quality_summary", res)
        code, res = run_cli("verify", "--assets-dir", self.assets, "--quality")
        self.assertEqual(code, 0, res)
        self.assertTrue(res["pass"])
        summary = res["quality_summary"]
        self.assertEqual((summary["sprites_checked"], summary["sprites_with_warnings"]), (1, 1))
        self.assertGreaterEqual(summary["total_warnings"], 1)
        self.assertFalse(res["quality_pass"])
        self.assertEqual(res["quality_results"][0]["file"], "noisy.png")
        code, res = run_cli("verify", "--assets-dir", self.assets, "--quality-strict")
        self.assertEqual(code, 1, res)
        self.assertFalse(res["pass"])
        code, res = run_cli("verify", "--assets-dir", self.assets, "--quality-rules", "jaggies", "--quality-strict")
        self.assertEqual(code, 0, res)
        self.assertEqual(res["quality_summary"]["rules"], ["jaggies"])


class SheetColsCliTest(_TmpDirTest):
    def test_anim_sheet_cols(self) -> None:
        master = self.dir / "hero.png"
        code, res = run_cli("draft", "knight_right", "--palette", HERO_PAL, "--out", master)
        self.assertEqual(code, 0, res)
        widths = {}
        for cols in (2, 12):
            sheet = self.dir / f"sheet_{cols}.png"
            code, res = run_cli("anim", master, "--rig", "humanoid", "--out-dir", self.dir / f"f{cols}",
                                "--prefix", "hero", "--sheet", sheet, "--sheet-cols", cols)
            self.assertEqual(code, 0, res)
            self.assertEqual(res["sheet"], str(sheet))
            with Image.open(sheet) as im:
                widths[cols] = im.size
        self.assertLess(widths[2][0], widths[12][0])
        self.assertGreater(widths[2][1], widths[12][1])
        # default sheet layout equals --sheet-cols 12
        sheet = self.dir / "sheet_default.png"
        run_cli("anim", master, "--rig", "humanoid", "--out-dir", self.dir / "fd", "--prefix", "hero",
                "--sheet", sheet)
        with Image.open(sheet) as a, Image.open(self.dir / "sheet_12.png") as b:
            self.assertTrue(_same(a, b))

    def test_parts_anim_sheet_uses_sections_and_cols(self) -> None:
        master = self.dir / "hero.png"
        run_cli("draft", "knight_right", "--palette", HERO_PAL, "--out", master)
        parts = self.dir / "parts.png"
        code, res = run_cli("parts", master, "--out", parts)
        self.assertEqual(code, 0, res)
        sizes = {}
        for cols in (3, 12):
            sheet = self.dir / f"psheet_{cols}.png"
            code, res = run_cli("anim", master, "--rig", "humanoid", "--parts", parts, "--out-dir",
                                self.dir / f"p{cols}", "--sheet", sheet, "--sheet-cols", cols)
            self.assertEqual(code, 0, res)
            with Image.open(sheet) as im:
                sizes[cols] = im.size
        self.assertLess(sizes[3][0], sizes[12][0])

    def test_fx_sheet_cols(self) -> None:
        sizes = {}
        for cols in (2, 12):
            sheet = self.dir / f"fx_{cols}.png"
            code, res = run_cli("fx", "--kinds", "sparkle", "--out-dir", self.dir / f"fx{cols}", "--frame-count", "6",
                                "--sheet", sheet, "--sheet-cols", cols)
            self.assertEqual(code, 0, res)
            with Image.open(sheet) as im:
                sizes[cols] = im.size
        self.assertLess(sizes[2][0], sizes[12][0])
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                cli.main(["fx", "--kinds", "sparkle", "--out-dir", str(self.dir / "fx0"), "--sheet-cols", "0"])

    def test_review_sheet_cols_wraps_renderer_only_during_call(self) -> None:
        from mode8 import sheet as sheet_mod

        seen = {}
        original = sheet_mod.render_contact_sheet

        def fake_gen(prompt, out_path, sheet_path=None):
            sheet_mod.render_contact_sheet([("a", Image.new("RGBA", (4, 4), RED))] * 5, sheet_path)
            with Image.open(sheet_path) as im:
                seen["cols"] = im.size
            return {}

        sheet = self.dir / "review.png"
        with cli._review_sheet_cols(fake_gen, 2) as kw:
            self.assertEqual(kw, {})
            self.assertIsNot(sheet_mod.render_contact_sheet, original)
            fake_gen("x", "o.png", sheet_path=str(sheet))
        self.assertIs(sheet_mod.render_contact_sheet, original)
        narrow = seen["cols"]
        original([("a", Image.new("RGBA", (4, 4), RED))] * 5, str(sheet))
        with Image.open(sheet) as im:
            self.assertLess(narrow[0], im.size[0])

        def new_gen(prompt, out_path, sheet_path=None, sheet_cols=12):
            return {}

        with cli._review_sheet_cols(new_gen, 3) as kw:
            self.assertEqual(kw, {"sheet_cols": 3})
            self.assertIs(sheet_mod.render_contact_sheet, original)

    def test_gen_and_inpaint_accept_sheet_cols(self) -> None:
        ap = cli._build_parser()
        g = ap.parse_args(["gen", "p", "--out", "o.png", "--sheet-cols", "4"])
        self.assertEqual(g.sheet_cols, 4)
        i = ap.parse_args(["inpaint", "m.png", "p", "--mask", "k.png", "--palette", "x", "--out", "o.png"])
        self.assertEqual(i.sheet_cols, 12)


def _layered_ase(path: Path) -> list[dict]:
    stack = [
        {"id": "body", "name": "Body", "visible": True, "opacity": 255},
        {"id": "shade", "name": "Shade", "visible": True, "opacity": 128},
        {"id": "sketch", "name": "Sketch", "visible": False, "opacity": 255},
    ]
    images = {
        "body": _solid((8, 8), RED, (1, 1, 7, 7)),
        "shade": _solid((8, 8), BLUE, (1, 4, 7, 7)),
        "sketch": _solid((8, 8), GREEN, (0, 0, 8, 2)),
    }
    write_aseprite_layers(str(path), stack, images)
    return stack


class ImportAndAsepriteCliTest(_TmpDirTest):
    def test_import_layers_keep_and_flatten(self) -> None:
        src = self.dir / "doc.aseprite"
        stack = _layered_ase(src)
        root = self.dir / "proj"
        code, res = run_cli("import", src, "--project-root", root, "--name", "kept", "--layers", "keep")
        self.assertEqual(code, 0, res)
        project = Mode8Project(root)
        kept = project.get_layers("kept")
        self.assertEqual([l["name"] for l in kept], [s["name"] for s in stack])
        self.assertEqual([l["visible"] for l in kept], [True, True, False])
        self.assertEqual([l["opacity"] for l in kept], [255, 128, 255])
        code, res = run_cli("import", src, "--project-root", root, "--name", "flat", "--layers", "flatten")
        self.assertEqual(code, 0, res)
        self.assertIsNone(project.get_layers("flat"))
        code, res = run_cli("import", src, "--project-root", root, "--name", "dflt")
        self.assertEqual(code, 0, res)
        self.assertIsNone(project.get_layers("dflt"))
        with Image.open(project.asset_dir("kept") / "master.png") as a, \
                Image.open(project.asset_dir("flat") / "master.png") as b:
            self.assertTrue(_same(a, b))

    def test_aseprite_export_project_layers(self) -> None:
        src = self.dir / "doc.aseprite"
        stack = _layered_ase(src)
        root = self.dir / "proj"
        run_cli("import", src, "--project-root", root, "--name", "hero", "--layers", "keep")
        out = self.dir / "out.aseprite"
        code, res = run_cli("aseprite", "export", "--project-root", root, "--asset", "hero", "--layered", "--out", out)
        self.assertEqual(code, 0, res)
        self.assertTrue(res["layers_exported"])
        self.assertEqual(res["layer_count"], 3)
        doc = read_aseprite(str(out))
        self.assertEqual([l["name"] for l in doc["layers"]], [s["name"] for s in stack])
        self.assertEqual([l["visible"] for l in doc["layers"]], [True, True, False])
        self.assertEqual([l["opacity"] for l in doc["layers"]], [255, 128, 255])
        # without --layers: the flattened master as one frame
        flat_out = self.dir / "flat.aseprite"
        code, res = run_cli("aseprite", "export", "--project-root", root, "--asset", "hero", "--out", flat_out)
        self.assertEqual(code, 0, res)
        self.assertFalse(res["layers_exported"])
        self.assertEqual(read_aseprite(str(flat_out))["size"], [8, 8])
        # flat asset + --layers is an error; mixing inputs and --project is an error
        run_cli("import", src, "--project-root", root, "--name", "flat")
        code, res = run_cli("aseprite", "export", "--project-root", root, "--asset", "flat", "--layered", "--out", out)
        self.assertEqual(code, 2)
        self.assertIn("no layers", res["error"]["msg"])
        code, res = run_cli("aseprite", "export", self.dir, "--project-root", root, "--asset", "hero", "--out", out)
        self.assertEqual(code, 2)
        code, res = run_cli("aseprite", "export", "--layered", "--out", out)
        self.assertEqual(code, 2)
        code, res = run_cli("aseprite", "export", "--out", out)
        self.assertEqual(code, 2)
        self.assertIn("inputs", res["error"]["msg"])

    def test_aseprite_export_frames_flow_unchanged(self) -> None:
        frames = self.dir / "frames"
        frames.mkdir()
        _solid((8, 8), RED, (1, 1, 7, 7)).save(frames / "idle_0.png")
        _solid((8, 8), BLUE, (1, 1, 7, 7)).save(frames / "idle_1.png")
        out = self.dir / "anim.aseprite"
        code, res = run_cli("aseprite", "export", frames, "--out", out, "--fps", "10")
        self.assertEqual(code, 0, res)
        self.assertEqual(res["frame_count"], 2)


class ParserSurfaceTest(unittest.TestCase):
    def test_layers_subcommand_surface(self) -> None:
        ap = cli._build_parser()
        sub = next(a for a in ap._actions if a.dest == "cmd")
        self.assertEqual(len(sub.choices), 30)  # 23 in v0.8; v0.9 ui + font; v1.0 schema; v1.1 list + compose; v1.2 skill; r2 icons
        self.assertIn("layers", sub.choices)
        ly = next(a for a in sub.choices["layers"]._actions if a.dest == "layers_cmd")
        self.assertEqual(set(ly.choices), {"list", "add", "set", "delete", "reorder", "merge-down", "flatten"})

    def test_emissive_help_documents_presets(self) -> None:
        for name in ("maps", "export"):
            help_text = cli._build_parser()._subparsers._group_actions[0].choices[name].format_help()
            for word in ("auto", "neon", "flame", "none", "#rrggbb", "--emissive-min-chroma",
                         "--emissive-min-lightness", "--emissive-exclude"):
                self.assertIn(word, help_text, (name, word))


if __name__ == "__main__":
    unittest.main()
