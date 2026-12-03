"""MCP surface for the v0.9.0 features: `mode8_export` engine formats + palette / pixels_per_unit,
`mode8_ui`, `mode8_font` and `mode8_project_init`.

Tools are exercised through `mcp_server.call_tool_sync` (SDK-independent), so these tests run with or
without the optional MCP SDK. No GPU, ComfyUI or network.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from mode8 import mcp_server
from mode8.engines import ENGINE_FORMATS
from mode8.export import EXPORT_FORMATS
from mode8.font import FONT_EXPORT_FORMATS
from mode8.pixelize import resolve_palette
from mode8.project import Mode8Project
from mode8.starters import TEMPLATES
from mode8.ui import UI_FORMATS, UI_STYLES

REPO_ROOT = Path(__file__).resolve().parent.parent
HERO_PAL = str(REPO_ROOT / "mode8" / "palettes" / "nes_crimson_hero.gpl")  # BC12
NEW_TOOLS = ("mode8_ui", "mode8_font", "mode8_project_init")


def call(name: str, args: dict, expect_error: bool = False) -> tuple[dict, list]:
    report, previews, is_error = mcp_server.call_tool_sync(name, args)
    if is_error != expect_error:
        raise AssertionError(f"{name}: is_error={is_error}, report={report}")
    return report, previews


def _preview_images(previews) -> list[Image.Image]:
    out = []
    for src, zoom in previews:
        data, _ = mcp_server.encode_png_preview(src, zoom)
        out.append(Image.open(io.BytesIO(base64.b64decode(data))))
    return out


def _sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class _TmpTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def error(self, name: str, args: dict) -> dict:
        report, previews = call(name, args, expect_error=True)
        self.assertFalse(report["ok"])
        self.assertEqual(previews, [])
        return report["error"]


class CatalogV09Test(unittest.TestCase):
    def test_tool_count_and_new_tools(self) -> None:
        specs = mcp_server._tool_specs()
        # round 2: + mode8_inpaint, mode8_autotile (T9-8), mode8_icons (T1-6); v1.1: + mode8_compose_vn, mode8_compose_iso
        self.assertEqual(len(specs), 33)
        self.assertEqual(len(mcp_server.TOOL_NAMES), 33)
        for name in NEW_TOOLS:
            self.assertIn(name, specs)
            self.assertIn(name, mcp_server.TOOL_NAMES)
        self.assertIn("mode8_project_init", mcp_server._THREADED_TOOLS)

    def test_new_schemas(self) -> None:
        specs = mcp_server._tool_specs()
        ui = specs["mode8_ui"]["schema"]
        self.assertEqual(ui["required"], ["out_dir"])
        self.assertEqual(ui["properties"]["style"]["enum"], list(UI_STYLES))
        self.assertEqual(ui["properties"]["formats"]["anyOf"][1]["items"]["enum"], list(UI_FORMATS))
        self.assertEqual(set(ui["properties"]), {"out_dir", "kinds", "palette", "style", "name", "formats", "size",
                                                 "source", "margins", "sheet", "godot_res_prefix", "font",
                                                 "materials", "studs", "outline_black", "preview", "preview_scale"})  # + T4-2, B-fix
        self.assertIs(ui["properties"]["studs"]["default"], False)  # bevel corner studs are opt-in (T4-2)
        self.assertIsNone(ui["properties"]["godot_res_prefix"]["default"])  # BC13: relative by default
        self.assertEqual(ui["properties"]["font"]["default"], "builtin")
        font = specs["mode8_font"]["schema"]
        self.assertEqual(font["required"], ["out_dir"])
        self.assertEqual(font["properties"]["scale"]["maximum"], 16)
        self.assertEqual(font["properties"]["formats"]["anyOf"][1]["items"]["enum"], list(FONT_EXPORT_FORMATS))
        self.assertEqual(set(font["properties"]), {"out_dir", "name", "color", "outline", "shadow", "scale",
                                                   "formats", "mono", "charset", "kern"})  # + T4-3
        self.assertEqual((font["properties"]["charset"]["default"], font["properties"]["kern"]["default"]),
                         ("latin1", True))
        self.assertIs(font["properties"]["mono"]["default"], False)  # BC18: proportional by default
        init = specs["mode8_project_init"]["schema"]
        # round 2 (T5-4): a template, or refresh_godot: true for an existing starter (one of the two is required)
        self.assertEqual(init["required"], ["project_root"])
        self.assertEqual(init["anyOf"], [{"required": ["template"]},
                                         {"required": ["refresh_godot"], "properties": {"refresh_godot": {"enum": [True]}}}])
        self.assertEqual(init["properties"]["template"]["enum"], [*TEMPLATES, None])
        self.assertEqual(set(init["properties"]), {"project_root", "template", "name", "force", "refresh_godot",
                                                   "assets"})
        export = specs["mode8_export"]["schema"]["properties"]
        self.assertEqual(export["formats"]["anyOf"][1]["items"]["enum"], list(EXPORT_FORMATS))
        for fmt in ENGINE_FORMATS:
            self.assertIn(fmt, export["formats"]["description"])
        self.assertIn("unity (experimental)", export["formats"]["description"])
        self.assertEqual(export["pixels_per_unit"]["minimum"], 1)
        self.assertIn("palette", export)
        for name in NEW_TOOLS:
            json.dumps(specs[name]["schema"])

    def test_schemas_validate_with_jsonschema(self) -> None:
        try:
            import jsonschema
        except ImportError:  # pragma: no cover - jsonschema ships with the mcp SDK
            self.skipTest("jsonschema not installed")
        specs = mcp_server._tool_specs()
        ui = jsonschema.Draft202012Validator(specs["mode8_ui"]["schema"])
        for margins in ("1,2,3,4", [1, 2, 3, 4], {"left": 1, "top": 2, "right": 3, "bottom": 4}, None):
            ui.validate({"out_dir": "o", "margins": margins})
        for bad in ([1, 2, 3], [1, 2, 3, -1], {"left": 1}, 5):
            self.assertFalse(ui.is_valid({"out_dir": "o", "margins": bad}), bad)
        self.assertFalse(ui.is_valid({"out_dir": "o", "formats": ["svg"]}))
        export = jsonschema.Draft202012Validator(specs["mode8_export"]["schema"])
        export.validate({"inputs": "x", "out_dir": "o", "formats": ["pixi", "unity"], "pixels_per_unit": 32})
        self.assertFalse(export.is_valid({"inputs": "x", "out_dir": "o", "formats": ["bogus"]}))
        self.assertFalse(export.is_valid({"inputs": "x", "out_dir": "o", "pixels_per_unit": 0}))
        init = jsonschema.Draft202012Validator(specs["mode8_project_init"]["schema"])
        self.assertFalse(init.is_valid({"project_root": "p", "template": "rpg"}))
        self.assertFalse(init.is_valid({"project_root": "p"}))
        self.assertFalse(init.is_valid({"project_root": "p", "refresh_godot": False}))
        self.assertTrue(init.is_valid({"project_root": "p", "refresh_godot": True}))

    def test_server_instructions_mention_new_tools(self) -> None:
        for name in NEW_TOOLS:
            self.assertIn(name, mcp_server.SERVER_INSTRUCTIONS)


class ExportEngineToolTest(_TmpTest):
    def setUp(self) -> None:
        super().setUp()
        draft = self.dir / "draft.png"
        call("mode8_draft", {"archetype": "humanoid_right", "out": str(draft), "palette": "nes_crimson_hero"})
        self.frames = self.dir / "frames"
        call("mode8_anim", {"master": str(draft), "out_dir": str(self.frames), "rig": "humanoid", "prefix": "hero"})

    def test_engine_formats_end_to_end(self) -> None:
        out = self.dir / "exp"
        report, previews = call("mode8_export", {
            "inputs": str(self.frames), "out_dir": str(out), "name": "hero",
            "formats": ["pixi", "phaser", "css", "love2d", "indexed", "unity"],
            "palette": "nes_crimson_hero", "pixels_per_unit": 24,
        })
        self.assertTrue(report["ok"])
        for fname in ("hero_atlas.png", "hero_pixi.json", "hero_atlas.json", "hero_phaser_anims.json",
                      "hero_phaser_atlas.json", "hero.css",
                      "hero_demo.html", "hero.lua", "hero_indexed.png", "hero.hex", "hero_atlas.png.meta"):
            self.assertTrue((out / fname).is_file(), fname)
        self.assertEqual(report["unity"]["pixels_per_unit"], 24)
        self.assertGreater(report["indexed"]["colors"], 5)
        self.assertEqual(len(_preview_images(previews)), 1)
        # comma-separated string form
        report, _ = call("mode8_export", {"inputs": str(self.frames), "out_dir": str(self.dir / "e2"),
                                          "name": "hero", "formats": "pixi,love2d"})
        self.assertEqual(report["formats"], ["pixi", "love2d"])

    def test_palette_and_pixels_per_unit_passthrough(self) -> None:
        calls: list[dict] = []

        def fake(src, out_dir, **kw):
            calls.append(kw)
            return {"files": []}

        with mock.patch("mode8.export.export_sprites", fake):
            call("mode8_export", {"inputs": "frames", "out_dir": "o", "formats": "unity,indexed",
                                  "palette": "nes_crimson_hero", "pixels_per_unit": 32})
            call("mode8_export", {"inputs": "frames", "out_dir": "o"})
        self.assertEqual(calls[0]["engine_options"], {"pixels_per_unit": 32})
        self.assertEqual(calls[0]["palette"], resolve_palette("nes_crimson_hero"))
        self.assertEqual(calls[0]["formats"], ["unity", "indexed"])
        self.assertIsNone(calls[1]["engine_options"])
        self.assertIsNone(calls[1]["palette"])

    def test_bad_format_and_options(self) -> None:
        with mock.patch("mode8.export.export_sprites", side_effect=AssertionError("called")) as spy:
            err = self.error("mode8_export", {"inputs": "frames", "out_dir": "o", "formats": "pixi,bogus"})
            self.assertEqual(err["type"], "InputError")
            self.assertIn("bogus", err["msg"])
            self.assertIn("unity", err["msg"])
            for ppu in (0, -3, True, "16", 1.5):
                with self.subTest(ppu=ppu):
                    err = self.error("mode8_export", {"inputs": "frames", "out_dir": "o", "formats": "unity",
                                                      "pixels_per_unit": ppu})
                    self.assertIn("pixels_per_unit", err["msg"])
            spy.assert_not_called()
        err = self.error("mode8_export", {"inputs": str(self.frames), "out_dir": str(self.dir / "x"),
                                          "formats": "indexed", "palette": "no_such_palette_xyz"})
        self.assertIn("no_such_palette_xyz", err["msg"])


class UiToolTest(_TmpTest):
    def test_ui_end_to_end(self) -> None:
        out = self.dir / "ui"
        report, previews = call("mode8_ui", {"out_dir": str(out), "kinds": ["dialog_box", "button"],
                                             "palette": "nes_crimson_hero", "style": "rounded"})
        self.assertTrue(report["ok"])
        self.assertEqual(report["tool"], "mode8_ui")
        self.assertTrue(report["lint"]["pass"])
        for fname in ("ui_ui.json", "ui_theme.tres", "ui_dialog_box.png", "ui_button_hover.png",
                      "ui_button_pressed_stylebox.tres"):
            self.assertTrue((out / fname).is_file(), fname)
        self.assertEqual(len(_preview_images(previews)), 1)
        # sheet preview + defaults (all kinds, bevel)
        sheet = self.dir / "sheet.png"
        report, previews = call("mode8_ui", {"out_dir": str(self.dir / "all"), "sheet": str(sheet)})
        self.assertEqual(report["style"], "bevel")
        from mode8.ui import UI_KINDS

        # round 2 (T4-2): the full kit gains checkbox, slider, tab, tooltip and cursor
        self.assertEqual(set(report["kinds"]), {"dialog_box", "panel", "button", "slot_frame", "health_bar",
                                                "checkbox", "slider", "tab", "tooltip", "cursor"})
        self.assertEqual(set(report["kinds"]), set(UI_KINDS))
        self.assertTrue(sheet.is_file())
        self.assertEqual(previews[0][0], str(sheet))
        # formats + size + res prefix
        report, _ = call("mode8_ui", {"out_dir": str(self.dir / "p"), "kinds": "panel", "formats": "png,godot",
                                      "size": "40x30", "godot_res_prefix": "res://ui", "name": "kit"})
        with Image.open(self.dir / "p" / "kit_panel.png") as im:
            self.assertEqual(im.size, (40, 30))
        self.assertIn("res://ui/kit_panel.png", (self.dir / "p" / "kit_panel_stylebox.tres").read_text())
        self.assertFalse((self.dir / "p" / "kit_ui.json").exists())

    def test_ui_reexport_margins_forms(self) -> None:
        kit = self.dir / "kit"
        call("mode8_ui", {"out_dir": str(kit), "kinds": "panel", "palette": HERO_PAL})
        src = str(kit / "ui_panel.png")
        for i, margins in enumerate(("4,5,6,7", [4, 5, 6, 7], {"left": 4, "top": 5, "right": 6, "bottom": 7})):
            with self.subTest(margins=margins):
                out = self.dir / f"re{i}"
                report, previews = call("mode8_ui", {"out_dir": str(out), "kinds": "panel", "source": src,
                                                     "margins": margins, "palette": "nes_crimson_hero"})
                self.assertEqual(report["piece_meta"]["panel"]["margins"],
                                 {"left": 4, "top": 5, "right": 6, "bottom": 7})
                self.assertEqual(_sha(out / "ui_panel.png"), _sha(src))
                self.assertTrue((out / "ui_panel_stylebox.tres").is_file())
                self.assertTrue(previews)

    def test_ui_palette_name_resolved_before_generate(self) -> None:
        seen = {}

        def fake(kinds, out_dir, **kw):
            seen.update(kw, kinds=kinds)
            return {"files": [], "lint": {"pass": True, "failed": {}}}

        with mock.patch("mode8.ui.generate_ui", fake):
            call("mode8_ui", {"out_dir": "o", "palette": "nes_crimson_hero", "kinds": "panel,button"})
        self.assertEqual(seen["palette"], resolve_palette("nes_crimson_hero"))
        self.assertEqual(seen["kinds"], ["panel", "button"])
        self.assertEqual(seen["formats"], ["png", "json", "godot"])
        self.assertIsNone(seen["margins"])

    def test_ui_error_paths(self) -> None:
        src = self.dir / "src.png"
        Image.new("RGBA", (16, 16), (200, 40, 40, 255)).save(src)
        out = str(self.dir / "ui")
        for bad in ("4,4", [1, 2, 3], "a,b,c,d", [1, 2, 3, True], [1, 2, 3, 1.5], 7):
            with self.subTest(margins=bad):
                err = self.error("mode8_ui", {"out_dir": out, "kinds": "panel", "source": str(src), "margins": bad})
                self.assertIn("margins", err["msg"])
        err = self.error("mode8_ui", {"out_dir": out, "kinds": "panel", "source": str(src), "margins": [1, 2, 3, -1]})
        self.assertIn("margin", err["msg"])
        err = self.error("mode8_ui", {"out_dir": out, "kinds": "panel", "source": str(src), "margins": "8,8,8,8"})
        self.assertIn("do not fit", err["msg"])
        err = self.error("mode8_ui", {"out_dir": out, "kinds": "panel", "source": str(src)})
        self.assertIn("margins", err["msg"])
        err = self.error("mode8_ui", {"out_dir": out, "kinds": "bogus_kind"})
        self.assertIn("bogus_kind", err["msg"])
        err = self.error("mode8_ui", {"out_dir": out, "style": "chrome"})
        self.assertIn("chrome", err["msg"])
        err = self.error("mode8_ui", {"out_dir": out, "formats": ["png", "svg"]})
        self.assertIn("svg", err["msg"])
        self.error("mode8_ui", {"out_dir": out, "name": "../evil"})
        self.error("mode8_ui", {"out_dir": out, "palette": "no_such_palette_xyz"})
        err = self.error("mode8_ui", {"kinds": "panel"})
        self.assertEqual(err["type"], "InputError")  # a missing required argument
        self.assertIn("missing required argument", err["msg"])
        self.assertFalse((self.dir / "evil").exists())


class FontToolTest(_TmpTest):
    def test_font_end_to_end(self) -> None:
        out = self.dir / "font"
        report, previews = call("mode8_font", {"out_dir": str(out), "color": "#ffcc00", "outline": "#000000",
                                               "scale": 2, "name": "hud"})
        self.assertTrue(report["ok"])
        for fname in ("hud.png", "hud.fnt", "hud_font.json"):
            self.assertTrue((out / fname).is_file(), fname)
        self.assertIn('page id=0 file="hud.png"', (out / "hud.fnt").read_text(encoding="utf-8"))
        self.assertEqual(report["scale"], 2)
        self.assertEqual(report["glyph_count"], 191)  # T4-3: Latin-1 by default (ASCII 95 + 96)
        self.assertEqual(report["charset"], "latin1")
        self.assertGreater(report["kerning_pairs"], 0)
        self.assertEqual(previews, [(str(out / "hud.png"), None)])
        report, _ = call("mode8_font", {"out_dir": str(self.dir / "a"), "charset": "ascii", "kern": False})
        self.assertEqual((report["glyph_count"], report["kerning_pairs"]), (95, 0))
        self.assertNotIn("kernings count", (self.dir / "a" / "font.fnt").read_text(encoding="utf-8"))
        self.assertEqual(len(_preview_images(previews)), 1)
        report, previews = call("mode8_font", {"out_dir": str(self.dir / "j"), "formats": ["json"]})
        self.assertIsNone(report["png"])
        self.assertEqual(previews, [])
        self.assertTrue((self.dir / "j" / "font_font.json").is_file())
        # defaults match the library: white glyphs, png+fnt+json
        report, _ = call("mode8_font", {"out_dir": str(self.dir / "d")})
        meta = json.loads((self.dir / "d" / "font_font.json").read_text(encoding="utf-8"))
        self.assertEqual((meta["color"], meta["outline"], meta["shadow"]), ("#ffffff", None, None))
        self.assertEqual(len(report["files"]), 3)

    def test_font_error_paths(self) -> None:
        out = self.dir / "font"
        err = self.error("mode8_font", {"out_dir": str(out), "color": "red-ish"})
        self.assertIn("color", err["msg"])
        err = self.error("mode8_font", {"out_dir": str(out), "outline": "#12"})
        self.assertIn("outline", err["msg"])
        for scale in (0, 17, True, "2", 1.5):
            with self.subTest(scale=scale):
                err = self.error("mode8_font", {"out_dir": str(out), "scale": scale})
                self.assertIn("scale", err["msg"])
        err = self.error("mode8_font", {"out_dir": str(out), "formats": "png,bmp"})
        self.assertIn("bmp", err["msg"])
        self.error("mode8_font", {"out_dir": str(out), "name": "a/b"})
        self.assertFalse(out.exists())


class ProjectInitToolTest(_TmpTest):
    def test_project_init_end_to_end(self) -> None:
        root = self.dir / "game"
        report, previews = call("mode8_project_init", {"project_root": str(root), "template": "topdown",
                                                       "name": "Quest"})
        self.assertTrue(report["ok"])
        self.assertEqual(report["template"], "topdown")
        self.assertEqual(report["palette"], "snes_16bit_overworld")
        self.assertTrue(report["lint"]["pass"])
        project = Mode8Project(root)
        self.assertEqual(project.load_config()["name"], "Quest")
        names = {row["name"] for row in project.list_assets()}
        self.assertEqual(names, set(report["assets"]))
        self.assertIn("hero", names)
        for name in names:
            self.assertTrue((project.asset_dir(name) / "master.png").is_file())
            first = project.history(name, limit=50)[0]
            self.assertEqual((first["op"], first["actor"]), ("create_asset", "agent"))
        self.assertTrue((root / report["outputs"]["font"]["dir"] / "font.fnt").is_file())  # where the report says
        self.assertEqual(len(_preview_images(previews)), 1)
        # tool output is usable by the other project tools
        info, _ = call("mode8_project_info", {"project_root": str(root)})
        self.assertEqual(info["asset_count"], len(names))
        # re-running skips everything; force regenerates identically
        before = {n: _sha(project.asset_dir(n) / "master.png") for n in names}
        again, _ = call("mode8_project_init", {"project_root": str(root), "template": "topdown"})
        self.assertEqual(set(again["skipped"]), names)
        self.assertEqual(again["assets"], [])
        forced, _ = call("mode8_project_init", {"project_root": str(root), "template": "topdown", "force": True})
        self.assertEqual(set(forced["reset"]), names)
        self.assertEqual({n: _sha(project.asset_dir(n) / "master.png") for n in names}, before)

    def test_every_template_scaffolds(self) -> None:
        for template in TEMPLATES:
            with self.subTest(template=template):
                root = self.dir / template
                report, _ = call("mode8_project_init", {"project_root": str(root), "template": template})
                self.assertTrue(report["assets"])
                self.assertTrue(report["lint"]["pass"], report["lint"])
                self.assertTrue((root / "mode8.toml").is_file())

    def test_project_init_error_paths(self) -> None:
        root = self.dir / "game"
        err = self.error("mode8_project_init", {"project_root": str(root), "template": "rpg_maker"})
        self.assertEqual(err["type"], "InputError")
        self.assertIn("rpg_maker", err["msg"])
        self.assertIn("topdown", err["msg"])
        self.assertFalse(root.exists())
        err = self.error("mode8_project_init", {"project_root": "", "template": "topdown"})
        self.assertIn("project_root", err["msg"])
        err = self.error("mode8_project_init", {"project_root": str(root)})
        self.assertEqual(err["type"], "InputError")  # a missing required argument
        self.assertIn("missing required argument", err["msg"])


class ReviewFixesV09McpTest(_TmpTest):
    """Regressions for the v0.9 MCP review findings."""

    def setUp(self) -> None:
        super().setUp()
        self.frames = self.dir / "frames"
        self.frames.mkdir()
        for i in range(2):
            Image.new("RGBA", (8, 8), (200, 40 + 40 * i, 40, 255)).save(self.frames / f"hero_{i}.png")

    def _export(self, **kw) -> dict:
        return {"inputs": str(self.frames), "out_dir": str(self.dir / "o"), **kw}

    def test_ui_and_font_run_in_a_worker_thread(self) -> None:
        self.assertIn("mode8_ui", mcp_server._THREADED_TOOLS)
        self.assertIn("mode8_font", mcp_server._THREADED_TOOLS)

    def test_pixels_per_unit_rule_matches_studio(self) -> None:
        # Integral JSON numbers (32 or 32.0) in 1..MAX_PIXELS_PER_UNIT; bools, fractions, strings rejected.
        from mode8.engines.unity import MAX_PIXELS_PER_UNIT
        schema = mcp_server._tool_specs()["mode8_export"]["schema"]["properties"]["pixels_per_unit"]
        self.assertEqual(schema["maximum"], MAX_PIXELS_PER_UNIT)
        calls: list[dict] = []

        def fake(src, out_dir, **kw):
            calls.append(kw)
            return {"files": []}

        with mock.patch("mode8.export.export_sprites", fake):
            call("mode8_export", self._export(formats="unity", pixels_per_unit=3.0))
            call("mode8_export", self._export(formats="unity", pixels_per_unit=MAX_PIXELS_PER_UNIT))
            for bad in (MAX_PIXELS_PER_UNIT + 1, 99999999999, 4097.0, 2.5, True, "32"):
                with self.subTest(ppu=bad):
                    err = self.error("mode8_export", self._export(formats="unity", pixels_per_unit=bad))
                    self.assertIn("pixels_per_unit", err["msg"])
        self.assertEqual([c["engine_options"] for c in calls],
                         [{"pixels_per_unit": 3}, {"pixels_per_unit": MAX_PIXELS_PER_UNIT}])
        self.assertIs(type(calls[0]["engine_options"]["pixels_per_unit"]), int)

    def test_guid_namespace_passes_through(self) -> None:
        plain, _ = call("mode8_export", self._export(formats="unity", out_dir=str(self.dir / "p")))
        a, _ = call("mode8_export", self._export(formats="unity", out_dir=str(self.dir / "a"), guid_namespace="gameA"))
        b, _ = call("mode8_export", self._export(formats="unity", out_dir=str(self.dir / "b"), guid_namespace="gameB"))
        self.assertEqual(len({plain["unity"]["guid"], a["unity"]["guid"], b["unity"]["guid"]}), 3)
        err = self.error("mode8_export", self._export(formats="unity", guid_namespace=7))
        self.assertIn("guid_namespace", err["msg"])
        self.assertIn("guid_namespace", mcp_server._tool_specs()["mode8_export"]["schema"]["properties"])

    def test_export_name_traversal_is_a_structured_error(self) -> None:
        for bad in ("../evil", "a/b", ".."):
            with self.subTest(name=bad):
                report, _, is_error = mcp_server.call_tool_sync("mode8_export", self._export(name=bad))
                self.assertTrue(is_error)
                self.assertEqual((report["ok"], report["tool"], report["error"]["type"]),
                                 (False, "mode8_export", "InputError"))
        self.assertEqual(list(self.dir.glob("evil*")), [])

    def test_ui_empty_kinds_is_an_error_like_the_cli(self) -> None:
        with mock.patch("mode8.ui.generate_ui", side_effect=AssertionError("called")) as spy:
            for empty in ("", " , ", []):
                with self.subTest(kinds=empty):
                    err = self.error("mode8_ui", {"out_dir": str(self.dir / "u"), "kinds": empty})
                    self.assertIn("no UI kinds", err["msg"])
            spy.assert_not_called()
        self.assertFalse((self.dir / "u").exists())

    def test_ui_source_rejects_size_and_style(self) -> None:
        src = self.dir / "piece.png"
        Image.new("RGBA", (16, 16), (200, 40, 40, 255)).save(src)
        base = {"out_dir": str(self.dir / "u"), "kinds": "panel", "source": str(src), "margins": [4, 4, 4, 4]}
        with mock.patch("mode8.ui.generate_ui", side_effect=AssertionError("called")) as spy:
            for extra, keys in (({"size": "20x20"}, "size"), ({"style": "bevel"}, "style"),
                                ({"size": [20, 20], "style": "scifi"}, "size, style")):
                with self.subTest(extra=extra):
                    err = self.error("mode8_ui", {**base, **extra})
                    self.assertIn(f"{keys} cannot be combined with source", err["msg"])
            spy.assert_not_called()
        report, _ = call("mode8_ui", base)  # still fine without them
        self.assertTrue(report["ok"])

    def test_ui_size_is_capped(self) -> None:
        seen: list = []

        def fake(kinds, out_dir, **kw):
            seen.append((kw["size"], kw["style"]))
            return {"files": [], "lint": {"pass": True, "failed": {}}}

        with mock.patch("mode8.ui.generate_ui", fake):
            for bad in ("1025x8", [8, 4096], [0, 8]):
                with self.subTest(size=bad):
                    err = self.error("mode8_ui", {"out_dir": "o", "kinds": "panel", "size": bad})
                    self.assertEqual(err["type"], "InputError")
                    self.assertTrue("1..1024" in err["msg"] or ">= 1" in err["msg"], err["msg"])
            call("mode8_ui", {"out_dir": "o", "kinds": "panel", "size": "1024x1024"})
        self.assertEqual(seen, [((1024, 1024), "bevel")])
        self.assertEqual(mcp_server.UI_MAX_SIDE, 1024)


if __name__ == "__main__":
    unittest.main()
