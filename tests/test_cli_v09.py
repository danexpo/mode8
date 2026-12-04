"""CLI surface for the v0.9.0 features: engine export formats (`--format pixi,...`, `--palette`,
`--pixels-per-unit`), `mode8 ui`, `mode8 font` and `mode8 init --template / --list-templates`.

Every test drives `mode8.cli.main` in-process and parses its JSON stdout. No GPU, ComfyUI or network.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from mode8 import cli
from mode8.engines import ENGINE_FORMATS
from mode8.export import EXPORT_FORMATS
from mode8.pixelize import load_palette, resolve_palette
from mode8.project import Mode8Project
from mode8.ui import UI_FORMATS, UI_STYLES

REPO_ROOT = Path(__file__).resolve().parent.parent
HERO_PAL = str(REPO_ROOT / "mode8" / "palettes" / "nes_crimson_hero.gpl")  # BC12


def run_cli(*argv) -> tuple[int, dict]:
    """Run `mode8 ...`; argparse usage errors come back as (2, {})."""
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main([str(a) for a in argv])
    except SystemExit as exc:
        return int(exc.code), {}
    out = buf.getvalue().strip().splitlines()
    return code, (json.loads(out[-1]) if out else {})


def _sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class _TmpDirTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def ok(self, *argv) -> dict:
        code, res = run_cli(*argv)
        self.assertEqual(code, 0, res)
        return res

    def fails(self, expect: int, *argv) -> dict:
        code, res = run_cli(*argv)
        self.assertEqual(code, expect, res)
        if expect in (2, 3) and res:  # argparse usage errors exit through SystemExit (no JSON captured here)
            self.assertFalse(res["ok"])
        if expect == 2 and res and res["error"]["type"] != "UsageError":
            self.assertIn(res["error"]["type"], ("InputError", "NotFoundError"), res)  # bad input: exit 2
        return res


class ParserSurfaceV09Test(unittest.TestCase):
    def test_subcommand_count_and_new_commands(self) -> None:
        ap = cli._build_parser()
        sub = next(a for a in ap._actions if a.dest == "cmd")
        self.assertEqual(len(sub.choices), 30)  # v1.0 adds schema, v1.1 adds list + compose, v1.2 adds skill, round 2 adds icons
        for name in ("ui", "font", "init", "export"):
            self.assertIn(name, sub.choices)
        init_dests = {a.dest for a in sub.choices["init"]._actions}
        self.assertTrue({"template", "force", "list_templates", "default_palette", "default_size", "comfy_url"} <= init_dests)
        export_dests = {a.dest for a in sub.choices["export"]._actions}
        self.assertTrue({"palette", "pixels_per_unit"} <= export_dests)

    def test_export_help_lists_every_format(self) -> None:
        help_text = cli._build_parser()._subparsers._group_actions[0].choices["export"].format_help()
        flat = " ".join(help_text.split())
        for fmt in EXPORT_FORMATS:
            self.assertIn(fmt, flat)
        self.assertIn("unity (experimental)", flat)
        self.assertIn("--pixels-per-unit", flat)

    def test_ui_and_font_parse_defaults(self) -> None:
        ap = cli._build_parser()
        u = ap.parse_args(["ui", "--out-dir", "o"])
        # --style defaults to None so `--source` + an explicit --style can be rejected; dispatch uses bevel.
        self.assertEqual((u.kinds, u.style, u.name, u.formats, u.margins, u.source), ("all", None, "ui",
                                                                                      "png,json,godot", None, None))
        u = ap.parse_args(["ui", "--out-dir", "o", "--source", "p.png", "--margins", "1, 2,3,4"])
        self.assertEqual((u.source, u.margins), ("p.png", (1, 2, 3, 4)))
        f = ap.parse_args(["font", "--out-dir", "o"])
        self.assertEqual((f.name, f.color, f.outline, f.shadow, f.scale, f.formats),
                         ("font", "#ffffff", None, None, 1, "png,fnt,json"))
        i = ap.parse_args(["init", "d", "--template", "topdown", "--force"])
        self.assertEqual((i.directory, i.template, i.force, i.list_templates), ("d", "topdown", True, False))


class ExportEngineCliTest(_TmpDirTest):
    def setUp(self) -> None:
        super().setUp()
        draft = self.dir / "draft.png"
        self.ok("draft", "humanoid_right", "--palette", "nes_crimson_hero", "--out", draft)
        self.frames = self.dir / "frames"
        self.ok("anim", draft, "--rig", "humanoid", "--out-dir", self.frames, "--prefix", "hero")

    def test_engine_formats_end_to_end(self) -> None:
        out = self.dir / "exp"
        res = self.ok("export", self.frames, "--out-dir", out, "--name", "hero", "--formats", "pixi,css,love2d,indexed")
        self.assertEqual(res["formats"], ["pixi", "css", "love2d", "indexed"])
        for fname in ("hero_atlas.png", "hero_atlas.json", "hero_pixi.json", "hero.css", "hero_demo.html",
                      "hero.lua", "hero_indexed.png", "hero.hex"):
            self.assertTrue((out / fname).is_file(), fname)
            self.assertIn(str(out / fname), res["files"])
        for fmt in ("pixi", "css", "love2d", "indexed"):
            self.assertIn(fmt, res)
        pixi = json.loads((out / "hero_pixi.json").read_text(encoding="utf-8"))
        self.assertIn("frames", pixi)
        self.assertIn("animations", pixi)
        self.assertIn("idle", res["pixi"]["animations"])
        self.assertTrue((out / "hero.lua").read_text(encoding="utf-8").strip())
        with Image.open(out / "hero_indexed.png") as im:
            self.assertEqual(im.mode, "P")
        # not requested -> not written
        self.assertFalse((out / "hero.tres").exists())
        self.assertFalse((out / "hero_atlas.png.meta").exists())

    def test_phaser_and_unity_with_pixels_per_unit(self) -> None:
        out = self.dir / "exp"
        res = self.ok("export", self.frames, "--out-dir", out, "--name", "hero", "--formats", "phaser,unity",
                      "--pixels-per-unit", "32")
        self.assertTrue((out / "hero_phaser_anims.json").is_file())
        self.assertTrue((out / "hero_atlas.png.meta").is_file())
        self.assertEqual(res["unity"]["pixels_per_unit"], 32)
        self.assertNotIn("experimental", res["unity"])  # `stability` is the one marker
        self.assertIn("spritePixelsToUnits: 32", (out / "hero_atlas.png.meta").read_text(encoding="utf-8"))
        res = self.ok("export", self.frames, "--out-dir", self.dir / "exp2", "--name", "hero", "--formats", "unity")
        self.assertEqual(res["unity"]["pixels_per_unit"], 16)

    def test_indexed_palette_option(self) -> None:
        own = self.ok("export", self.frames, "--out-dir", self.dir / "own", "--name", "hero", "--formats", "indexed")
        pal = self.ok("export", self.frames, "--out-dir", self.dir / "pal", "--name", "hero", "--formats", "indexed",
                      "--palette", "nes_crimson_hero")
        pal_hex = {"%02x%02x%02x" % tuple(int(v) for v in c) for c in load_palette(HERO_PAL)}
        written = set((self.dir / "pal" / "hero.hex").read_text(encoding="utf-8").split())
        self.assertTrue(pal_hex <= written)
        self.assertGreater(pal["indexed"]["colors"], own["indexed"]["colors"])

    def test_palette_and_pixels_per_unit_map_to_engine_options(self) -> None:
        calls: list[dict] = []

        def fake(src, out_dir, **kw):
            calls.append(kw)
            return {"files": []}

        with mock.patch.object(cli, "export_sprites", fake):
            self.ok("export", self.frames, "--out-dir", "o", "--formats", "unity,indexed", "--palette",
                    "nes_crimson_hero", "--pixels-per-unit", "24")
            self.ok("export", self.frames, "--out-dir", "o")
        self.assertEqual(calls[0]["engine_options"], {"pixels_per_unit": 24})
        self.assertEqual(calls[0]["palette"], resolve_palette("nes_crimson_hero"))
        self.assertTrue(calls[0]["palette"].endswith(".gpl"))
        self.assertEqual(calls[0]["formats"], ["unity", "indexed"])
        self.assertIsNone(calls[1]["engine_options"])
        self.assertIsNone(calls[1]["palette"])
        self.assertEqual(calls[1]["formats"], ["atlas", "godot", "gif"])

    def test_bad_format_and_options(self) -> None:
        with mock.patch.object(cli, "export_sprites", side_effect=AssertionError("called")) as spy:
            res = self.fails(2, "export", self.frames, "--out-dir", self.dir / "x", "--formats", "pixi,bogus")
            self.assertIn("bogus", res["error"]["msg"])
            for fmt in ENGINE_FORMATS:
                self.assertIn(fmt, res["error"]["msg"])
            spy.assert_not_called()
        self.assertFalse((self.dir / "x").exists())
        self.fails(2, "export", self.frames, "--out-dir", self.dir / "x", "--formats", "unity",
                   "--pixels-per-unit", "0")
        self.fails(2, "export", self.frames, "--out-dir", self.dir / "x", "--pixels-per-unit", "abc")
        res = self.fails(2, "export", self.frames, "--out-dir", self.dir / "x", "--formats", "indexed",
                         "--palette", "no_such_palette_xyz")
        self.assertIn("no_such_palette_xyz", res["error"]["msg"])

    def test_classic_formats_unchanged(self) -> None:
        out = self.dir / "exp"
        res = self.ok("export", self.frames, "--out-dir", out, "--name", "hero")
        self.assertEqual(res["formats"], ["atlas", "godot", "gif"])
        for fname in ("hero_atlas.png", "hero_atlas.json", "hero.tres", "hero.gif"):
            self.assertTrue((out / fname).is_file(), fname)


class UiCliTest(_TmpDirTest):
    def test_ui_end_to_end(self) -> None:
        out = self.dir / "ui"
        sheet = self.dir / "sheet.png"
        res = self.ok("ui", "--kinds", "dialog_box,button", "--palette", "nes_crimson_hero", "--style", "bevel",
                      "--out-dir", out, "--sheet", sheet)
        self.assertEqual(res["kinds"], ["dialog_box", "button"])
        self.assertEqual(res["style"], "bevel")
        self.assertTrue(res["lint"]["pass"], res["lint"])
        expected = ["ui_ui.json", "ui_theme.tres", "ui_dialog_box.png", "ui_dialog_box_stylebox.tres"]
        for state in ("normal", "hover", "pressed", "disabled"):
            expected += [f"ui_button_{state}.png", f"ui_button_{state}_stylebox.tres"]
        for fname in expected:
            self.assertTrue((out / fname).is_file(), fname)
        self.assertTrue(sheet.is_file())
        self.assertEqual(set(res["pieces"]), {"dialog_box", "button_normal", "button_hover", "button_pressed",
                                              "button_disabled"})
        manifest = json.loads((out / "ui_ui.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["palette"], "nes_crimson_hero.gpl")
        # BC13: the StyleBox references its PNG relative to itself (works at any res:// depth)
        tres = (out / "ui_dialog_box_stylebox.tres").read_text()
        self.assertIn('path="ui_dialog_box.png"', tres)
        self.assertNotIn("res://", tres)
        self.ok("ui", "--kinds", "dialog_box", "--palette", "nes_crimson_hero", "--out-dir", self.dir / "ui_abs",
                "--godot-res-prefix", "res://assets")
        self.assertIn("res://assets/ui_dialog_box.png",
                      (self.dir / "ui_abs" / "ui_dialog_box_stylebox.tres").read_text())
        # deterministic
        again = self.ok("ui", "--kinds", "dialog_box,button", "--palette", "nes_crimson_hero", "--out-dir",
                        self.dir / "ui2")
        self.assertEqual(_sha(out / "ui_dialog_box.png"), _sha(self.dir / "ui2" / "ui_dialog_box.png"))
        self.assertEqual(again["lint"], res["lint"])

    def test_ui_all_kinds_styles_name_formats_size(self) -> None:
        for style in UI_STYLES:
            with self.subTest(style=style):
                out = self.dir / style
                res = self.ok("ui", "--out-dir", out, "--style", style, "--name", "kit", "--formats", "png",
                              "--godot-res-prefix", "res://ui")
                self.assertEqual(res["formats"], ["png"])
                self.assertTrue((out / "kit_panel.png").is_file())
                self.assertTrue((out / "kit_health_bar_fill.png").is_file())
                self.assertFalse((out / "kit_ui.json").exists())
                self.assertFalse((out / "kit_theme.tres").exists())
        out = self.dir / "sized"
        res = self.ok("ui", "--kinds", "panel", "--size", "40x30", "--formats", "png,godot", "--godot-res-prefix",
                      "res://ui", "--out-dir", out)
        with Image.open(out / "ui_panel.png") as im:
            self.assertEqual(im.size, (40, 30))
        self.assertIn("res://ui/ui_panel.png", (out / "ui_panel_stylebox.tres").read_text())
        self.assertEqual(res["formats"], ["png", "godot"])
        self.assertEqual(set(UI_FORMATS), {"png", "json", "godot"})

    def test_ui_reexport_from_source(self) -> None:
        kit = self.dir / "kit"
        self.ok("ui", "--kinds", "panel", "--out-dir", kit, "--palette", HERO_PAL)
        edited = self.dir / "edited.png"
        with Image.open(kit / "ui_panel.png") as im:
            im.save(edited)
            size = im.size
        out = self.dir / "re"
        res = self.ok("ui", "--kinds", "panel", "--source", edited, "--margins", "4,5,6,7", "--out-dir", out,
                      "--palette", "nes_crimson_hero")
        self.assertEqual(res["piece_meta"]["panel"]["margins"], {"left": 4, "top": 5, "right": 6, "bottom": 7})
        self.assertEqual(res["piece_meta"]["panel"]["size"], list(size))
        self.assertEqual(res["pieces"], {"panel": str(out / "ui_panel.png")})
        self.assertEqual(res["source"], {"path": str(edited), "copied": True})
        for fname in ("ui_panel.png", "ui_panel_ui.json", "ui_panel_stylebox.tres"):
            self.assertTrue((out / fname).is_file(), fname)
        self.assertEqual(_sha(out / "ui_panel.png"), _sha(edited))
        self.assertTrue(res["lint"]["pass"])
        # a hand-edit with off-palette pixels still exports but fails lint -> exit 1
        a = np.array(Image.open(edited).convert("RGBA"))
        a[size[1] // 2, size[0] // 2] = (1, 254, 3, 255)
        Image.fromarray(a, "RGBA").save(self.dir / "offpal.png")
        code, res = run_cli("ui", "--kinds", "panel", "--source", self.dir / "offpal.png", "--margins", "4,4,4,4",
                            "--out-dir", self.dir / "off", "--palette", "nes_crimson_hero")
        self.assertEqual(code, 1, res)
        self.assertFalse(res["lint"]["pass"])
        self.assertTrue((self.dir / "off" / "ui_panel.png").is_file())

    def test_ui_palette_name_is_resolved_to_a_path(self) -> None:
        seen = {}

        def fake(kinds, out_dir, **kw):
            seen.update(kw, kinds=kinds)
            return {"files": [], "pass": True, "lint": {"pass": True, "failed": {}}}

        with mock.patch.object(cli, "generate_ui", fake):
            self.ok("ui", "--kinds", "button", "--palette", "nes_crimson_hero", "--out-dir", "o")
        self.assertEqual(seen["palette"], resolve_palette("nes_crimson_hero"))
        self.assertTrue(Path(seen["palette"]).is_file())
        self.assertEqual((seen["kinds"], seen["margins"], seen["source"], seen["size"]), ("button", None, None, None))
        self.assertEqual(seen["style"], "bevel")

    def test_ui_error_paths(self) -> None:
        out = self.dir / "ui"
        src = self.dir / "src.png"
        Image.new("RGBA", (16, 16), (200, 40, 40, 255)).save(src)
        # malformed margins are usage errors
        for bad in ("4,4", "a,b,c,d", "1,2,3,-1", "1,2,3,4,5"):
            with self.subTest(margins=bad):
                self.fails(2, "ui", "--kinds", "panel", "--source", src, "--margins", bad, "--out-dir", out)
        # margins that leave no stretchable pixel
        res = self.fails(2, "ui", "--kinds", "panel", "--source", src, "--margins", "8,8,8,8", "--out-dir", out)
        self.assertIn("do not fit", res["error"]["msg"])
        # --from without --margins and vice versa
        res = self.fails(2, "ui", "--kinds", "panel", "--source", src, "--out-dir", out)
        self.assertIn("margins", res["error"]["msg"])
        self.fails(2, "ui", "--kinds", "panel", "--margins", "2,2,2,2", "--out-dir", out)
        res = self.fails(2, "ui", "--kinds", "panel", "--source", self.dir / "missing.png", "--margins", "2,2,2,2",
                         "--out-dir", out)
        self.assertIn("not found", res["error"]["msg"])
        res = self.fails(2, "ui", "--kinds", "dialog_box,bogus_kind", "--out-dir", out)
        self.assertIn("bogus_kind", res["error"]["msg"])
        res = self.fails(2, "ui", "--formats", "png,svg", "--out-dir", out)
        self.assertIn("svg", res["error"]["msg"])
        self.fails(2, "ui", "--style", "chrome", "--out-dir", out)
        self.fails(2, "ui", "--name", "../evil", "--out-dir", out)
        self.fails(2, "ui", "--godot-res-prefix", "/abs/path", "--out-dir", out)
        self.fails(2, "ui", "--palette", "no_such_palette_xyz", "--out-dir", out)
        self.fails(2, "ui", "--size", "10", "--out-dir", out)
        self.fails(2, "ui")  # --out-dir is required
        self.assertFalse((self.dir / "evil").exists())


class FontCliTest(_TmpDirTest):
    def test_font_end_to_end(self) -> None:
        out = self.dir / "font"
        res = self.ok("font", "--out-dir", out)
        for fname in ("font.png", "font.fnt", "font_font.json"):
            self.assertTrue((out / fname).is_file(), fname)
        self.assertEqual(res["glyph_count"], 191)  # T4-3: Latin-1 + kerning by default
        fnt = (out / "font.fnt").read_text(encoding="utf-8")
        self.assertTrue(fnt.startswith("info face=\"font\""))
        self.assertIn('page id=0 file="font.png"', fnt)
        self.assertIn("chars count=191", fnt)
        self.assertIn(f"kernings count={res['kerning_pairs']}", fnt)
        ascii_ = self.ok("font", "--out-dir", self.dir / "ascii", "--charset", "ascii", "--no-kern")
        self.assertEqual((ascii_["glyph_count"], ascii_["kerning_pairs"]), (95, 0))
        ascii_fnt = (self.dir / "ascii" / "font.fnt").read_text(encoding="utf-8")
        self.assertIn("chars count=95", ascii_fnt)
        self.assertNotIn("kernings count", ascii_fnt)
        with Image.open(out / "font.png") as im:
            self.assertEqual(list(im.size), res["atlas_size"])
            colors = {c for _, c in im.convert("RGBA").getcolors(1 << 16)}
        self.assertEqual({c for c in colors if c[3]}, {(255, 255, 255, 255)})

    def test_font_color_outline_shadow_scale_name_format(self) -> None:
        out = self.dir / "font"
        base = self.ok("font", "--out-dir", self.dir / "base")
        res = self.ok("font", "--out-dir", out, "--name", "hud", "--color", "#ffcc00", "--outline", "#000000",
                      "--shadow", "#203040", "--scale", "2")
        self.assertEqual(res["scale"], 2)
        self.assertGreater(res["atlas_size"][0], base["atlas_size"][0])
        meta = json.loads((out / "hud_font.json").read_text(encoding="utf-8"))
        self.assertEqual((meta["color"], meta["outline"], meta["shadow"]), ("#ffcc00", "#000000", "#203040"))
        self.assertIn('file="hud.png"', (out / "hud.fnt").read_text(encoding="utf-8"))
        with Image.open(out / "hud.png") as im:
            colors = {c[:3] for _, c in im.convert("RGBA").getcolors(1 << 16) if c[3]}
        self.assertEqual(colors, {(255, 204, 0), (0, 0, 0), (32, 48, 64)})
        only = self.ok("font", "--out-dir", self.dir / "only", "--formats", "fnt")
        self.assertTrue((self.dir / "only" / "font.fnt").is_file())
        self.assertTrue((self.dir / "only" / "font.png").is_file())  # the .fnt page needs its atlas
        self.assertFalse((self.dir / "only" / "font_font.json").exists())
        self.assertIsNone(only["json"])
        # byte-deterministic
        self.ok("font", "--out-dir", self.dir / "again", "--name", "hud", "--color", "#ffcc00", "--outline",
                "#000000", "--shadow", "#203040", "--scale", "2")
        for fname in ("hud.png", "hud.fnt", "hud_font.json"):
            self.assertEqual(_sha(out / fname), _sha(self.dir / "again" / fname))

    def test_font_error_paths(self) -> None:
        out = self.dir / "font"
        res = self.fails(2, "font", "--out-dir", out, "--color", "not-a-color")
        self.assertIn("color", res["error"]["msg"])
        res = self.fails(2, "font", "--out-dir", out, "--outline", "#12345")
        self.assertIn("outline", res["error"]["msg"])
        self.fails(2, "font", "--out-dir", out, "--shadow", "#zzzzzz")
        res = self.fails(2, "font", "--out-dir", out, "--scale", "17")
        self.assertIn("scale", res["error"]["msg"])
        self.fails(2, "font", "--out-dir", out, "--scale", "0")
        res = self.fails(2, "font", "--out-dir", out, "--formats", "png,bmp")
        self.assertIn("bmp", res["error"]["msg"])
        self.fails(2, "font", "--out-dir", out, "--name", "../x")
        self.fails(2, "font")
        self.assertFalse(out.exists(), "nothing is written when validation fails")


class InitTemplateCliTest(_TmpDirTest):
    def test_list_templates(self) -> None:
        from mode8.starters import TEMPLATES

        res = self.ok("init", "--list-templates")
        self.assertEqual(res["templates"], list(TEMPLATES))
        self.assertEqual(tuple(res["templates"]), cli.STARTER_TEMPLATES)
        self.assertEqual([d["template"] for d in res["details"]], list(TEMPLATES))
        topdown = next(d for d in res["details"] if d["template"] == "topdown")
        self.assertEqual(topdown["palette"], "snes_16bit_overworld")
        self.assertIn("hero", topdown["assets"])

    def test_init_template_topdown_end_to_end(self) -> None:
        root = self.dir / "game"
        res = self.ok("init", root, "--template", "topdown", "--name", "Quest")
        self.assertEqual(res["template"], "topdown")
        self.assertEqual(res["palette"], "snes_16bit_overworld")
        self.assertEqual(Path(res["project_root"]), root.resolve())
        self.assertTrue(res["assets"])
        self.assertTrue(res["next"])
        self.assertTrue(res["lint"]["pass"], res["lint"])
        self.assertEqual(res["skipped"], [])
        for rel in (res["outputs"]["ui_kit"]["files"] + res["outputs"]["font"]["files"]):
            self.assertTrue((root / rel).is_file(), rel)
        # the font and the UI kit sit where the report says (BC15: inside the starter's Godot project)
        self.assertTrue((root / res["outputs"]["font"]["dir"] / "font.fnt").is_file())
        self.assertTrue((root / res["outputs"]["ui_kit"]["dir"] / "ui_theme.tres").is_file())
        self.assertTrue((root / "mode8.toml").is_file())
        project = Mode8Project(root)
        cfg = project.load_config()
        self.assertEqual(cfg["name"], "Quest")
        self.assertEqual(cfg["default_palette"], "snes_16bit_overworld")
        names = {row["name"] for row in project.list_assets()}
        self.assertEqual(names, set(res["assets"]))
        # BC15 + round 2 (T5-1): the asset list is the template's own catalog (trees became pine / birch / sapling
        # variants); the core of a top-down game is always there
        from mode8.starters import describe_templates

        catalog = next(d for d in describe_templates() if d["template"] == "topdown")
        self.assertLessEqual(set(catalog["assets"]), names)
        for name in ("hero", "grass", "dirt", "water", "chest", "signpost", "ui_dialog_box"):
            self.assertIn(name, names)
        for name in names:
            self.assertTrue((project.asset_dir(name) / "master.png").is_file(), name)
            self.assertEqual(project.history(name, limit=50)[0]["op"], "create_asset")
        hero = project.get_asset("hero")
        self.assertTrue((project.asset_dir("hero") / "draft.png").is_file())
        self.assertTrue(hero["frames"])
        # a second run never overwrites: everything is skipped and the masters are untouched
        before = {n: _sha(project.asset_dir(n) / "master.png") for n in names}
        again = self.ok("init", root, "--template", "topdown")
        self.assertTrue(again["skipped"])
        self.assertEqual({n: _sha(project.asset_dir(n) / "master.png") for n in names}, before)
        self.assertEqual(set(again["skipped"]), names)
        self.assertEqual(again["assets"], [])
        forced = self.ok("init", root, "--template", "topdown", "--force")
        self.assertEqual(forced["skipped"], [])
        self.assertEqual(set(forced["reset"]), names)
        # deterministic: the regenerated masters are byte-identical
        self.assertEqual({n: _sha(project.asset_dir(n) / "master.png") for n in names}, before)

    def test_init_template_error_paths(self) -> None:
        root = self.dir / "game"
        res = self.fails(2, "init", root, "--template", "rpg_maker")
        self.assertIn("rpg_maker", res["error"]["msg"])
        self.assertIn("topdown", res["error"]["msg"])
        self.assertFalse((root / "mode8.toml").exists())
        for flag, value in (("--default-palette", "nes_crimson_hero"), ("--default-size", "16x16"),
                            ("--comfy-url", "http://x:1")):
            with self.subTest(flag=flag):
                res = self.fails(2, "init", root, "--template", "topdown", flag, value)
                self.assertIn(flag, res["error"]["msg"])
        res = self.fails(2, "init", root, "--force")
        self.assertIn("--template", res["error"]["msg"])
        self.assertFalse((root / "mode8.toml").exists())

    def test_init_template_forwards_arguments_and_lint_exit_code(self) -> None:
        from mode8 import starters

        seen = []

        def fake(root, template, name=None, force=False, **kw):
            seen.append((root, template, name, force, kw))
            return {"project": root, "template": template, "assets": [], "skipped": [], "next": [],
                    "pass": len(seen) == 1,
                    "lint": {"pass": len(seen) == 1, "checked": 1, "failed": [] if len(seen) == 1 else ["x"]}}

        with mock.patch.object(starters, "scaffold_project", fake):
            self.ok("init", self.dir / "g", "--template", "scifi", "--name", "N", "--force")
            code, res = run_cli("init", self.dir / "g", "--template", "scifi")
        self.assertEqual(seen[0], (str(self.dir / "g"), "scifi", "N", True, {}))
        self.assertEqual(seen[1][2:4], (None, False))
        self.assertEqual(code, 1, res)
        self.assertEqual(res["lint"]["failed"], ["x"])

    def test_plain_init_keeps_defaults(self) -> None:
        res = self.ok("init", self.dir / "a")["config"]
        self.assertEqual(res["default_palette"], "nes_crimson_hero")
        self.assertEqual(res["default_size"], [64, 72])  # BC3: the sprite art type's canvas
        self.assertEqual(res["comfy_url"], "http://127.0.0.1:8188")
        res = self.ok("init", self.dir / "b", "--name", "B", "--default-palette", "cyberpunk_neon", "--default-size", "16x24",
                      "--comfy-url", "http://127.0.0.1:9999")["config"]
        self.assertEqual((res["name"], res["default_palette"], res["default_size"], res["comfy_url"]),
                         ("B", "cyberpunk_neon", [16, 24], "http://127.0.0.1:9999"))
        self.fails(2, "init", self.dir / "c", "--default-size", "big")


class ReviewFixesV09CliTest(_TmpDirTest):
    """Regressions for the v0.9 CLI review findings."""

    def setUp(self) -> None:
        super().setUp()
        self.frames = self.dir / "frames"
        self.frames.mkdir()
        for i in range(2):
            Image.new("RGBA", (8, 8), (200, 40 + 40 * i, 40, 255)).save(self.frames / f"hero_{i}.png")

    @staticmethod
    def _help(cmd: str) -> str:
        text = cli._build_parser()._subparsers._group_actions[0].choices[cmd].format_help()
        return " ".join(text.split())

    def test_export_help_tags_only_unity_experimental(self) -> None:
        flat = self._help("export")
        self.assertEqual(flat.count("(experimental)"), 1, flat)
        self.assertIn("unity (experimental)", flat)
        self.assertNotIn("pixi (experimental)", flat)
        self.assertIn("1..4096", flat)
        self.assertIn("--guid-namespace", flat)
        self.assertNotIn("--unity-guid-namespace", flat)

    def test_ui_help_separates_kinds_from_piece_keys(self) -> None:
        flat = self._help("ui")
        kinds_help = flat.split("options:", 1)[1].split("--kinds KINDS", 1)[1].split("--out-dir", 1)[0]
        self.assertIn("dialog_box, panel, button, slot_frame, health_bar", kinds_help)
        self.assertIn("With --source, name the single piece key", kinds_help)
        self.assertIn("1..1024", flat)

    def test_pixels_per_unit_upper_bound_is_a_json_error(self) -> None:
        out = self.dir / "o"
        with mock.patch.object(cli, "export_sprites", side_effect=AssertionError("called")) as spy:
            for bad in ("99999999999", "4097"):
                with self.subTest(ppu=bad):
                    res = self.fails(2, "export", self.frames, "--out-dir", out, "--formats", "unity",
                                     "--pixels-per-unit", bad)
                    self.assertIn("4096", res["error"]["msg"])
            spy.assert_not_called()
        self.assertFalse(out.exists())
        res = self.ok("export", self.frames, "--out-dir", out, "--formats", "unity", "--pixels-per-unit", "4096")
        self.assertEqual(res["unity"]["pixels_per_unit"], 4096)

    def test_guid_namespace_passes_through(self) -> None:
        calls: list[dict] = []

        def fake(src, out_dir, **kw):
            calls.append(kw)
            return {"files": []}

        with mock.patch.object(cli, "export_sprites", fake):
            self.ok("export", self.frames, "--out-dir", "o", "--formats", "unity", "--guid-namespace", "gameA")
            self.ok("export", self.frames, "--out-dir", "o", "--formats", "unity")
        self.assertEqual(calls[0]["engine_options"], {"guid_namespace": "gameA"})
        self.assertIsNone(calls[1]["engine_options"])
        plain = self.ok("export", self.frames, "--out-dir", self.dir / "p", "--formats", "unity")
        a = self.ok("export", self.frames, "--out-dir", self.dir / "a", "--formats", "unity",
                    "--guid-namespace", "gameA")
        b = self.ok("export", self.frames, "--out-dir", self.dir / "b", "--formats", "unity",
                    "--guid-namespace", "gameB")
        self.assertEqual(len({plain["unity"]["guid"], a["unity"]["guid"], b["unity"]["guid"]}), 3)

    def test_export_name_traversal_is_a_json_error(self) -> None:
        out = self.dir / "o"
        for bad in ("../evil", "a/b", ".."):
            with self.subTest(name=bad):
                res = self.fails(2, "export", self.frames, "--out-dir", out, "--name", bad)
                self.assertEqual(res["error"]["type"], "InputError")
        self.assertEqual(list(self.dir.glob("evil*")), [])
        self.assertFalse(any(out.glob("*")) if out.exists() else False)

    def test_ui_from_rejects_size_and_style(self) -> None:
        src = self.dir / "piece.png"
        Image.new("RGBA", (16, 16), (200, 40, 40, 255)).save(src)
        with mock.patch.object(cli, "generate_ui", side_effect=AssertionError("called")) as spy:
            for extra, flag in ((["--size", "20x20"], "--size"), (["--style", "bevel"], "--style"),
                                (["--size", "20x20", "--style", "scifi"], "--size, --style")):
                with self.subTest(extra=extra):
                    res = self.fails(2, "ui", "--kinds", "panel", "--source", src, "--margins", "4,4,4,4",
                                     "--out-dir", self.dir / "o", *extra)
                    self.assertIn(f"{flag} cannot be combined with --source", res["error"]["msg"])
            spy.assert_not_called()

    def test_ui_size_is_capped(self) -> None:
        seen: list = []

        def fake(kinds, out_dir, **kw):
            seen.append(kw["size"])
            return {"files": [], "pass": True, "lint": {"pass": True, "failed": {}}}

        with mock.patch.object(cli, "generate_ui", fake):
            for bad in ("1025x10", "10x5000"):
                with self.subTest(size=bad):
                    res = self.fails(2, "ui", "--kinds", "panel", "--size", bad, "--out-dir", self.dir / "o")
                    self.assertIn("1..1024", res["error"]["msg"])
            self.ok("ui", "--kinds", "panel", "--size", "1024x1024", "--out-dir", self.dir / "o")
        self.assertEqual(seen, [(1024, 1024)])

    def test_ui_empty_kinds_is_an_error(self) -> None:
        res = self.fails(2, "ui", "--kinds", "", "--out-dir", self.dir / "o")
        self.assertIn("no UI kinds", res["error"]["msg"])


if __name__ == "__main__":
    unittest.main()
